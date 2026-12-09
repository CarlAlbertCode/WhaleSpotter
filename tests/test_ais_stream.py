import io
import gzip
import threading
import zlib
import json
import tempfile
import time
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from email.message import Message
from pathlib import Path
from unittest.mock import Mock, patch

import run
from ais_stream import LiveAIS, StreamResponse, STREAM_BOUNDS, SNAPSHOT_SECONDS


def vessel(mmsi=257000001, seconds=0, **extra):
    return dict({'mmsi':mmsi,'name':'UNKNOWN ROLE','lat':70.07,'lon':21.94,'speed':2.,
        'ts':run.timestamp((datetime.now(timezone.utc)+timedelta(seconds=seconds)).isoformat()),
        'kind':'vessel','ship_type':0,'length':None,'course':90.,'heading':None}, **extra)


class AISStreamTest(unittest.TestCase):
    def setUp(self):
        self.backend = Mock()
        self.backend.persist_stream_positions.side_effect = lambda v: len(v)
        self.clock = [100.]
        self.service = LiveAIS(self.backend, clock=lambda:self.clock[0])

    def test_cursors_send_only_changed_boats_and_never_remove_others(self):
        a,b = vessel(),vessel(257000002)
        self.service.ingest([a,b],'BarentsWatch AIS')
        first = self.service.view()
        self.assertFalse(first['delta'])
        for i in range(100):self.assertEqual(self.service.view(first['cursor'])['vessels'],[])
        newer = vessel(seconds=5,lon=21.95)
        self.service.ingest([newer],'BarentsWatch AIS')
        delta = self.service.view(first['cursor'])
        self.assertTrue(delta['delta'])
        self.assertEqual(delta['total'],2)
        self.assertEqual(len(delta['vessels']),1)
        self.assertEqual(delta['vessels'][0]['lon'],21.95)
        self.backend.fetch_barentswatch.assert_not_called()
        self.backend.persist_stream_positions.assert_not_called()
        self.service.flush()
        self.assertEqual(self.backend.persist_stream_positions.call_count,1)
        self.assertEqual(len(self.backend.persist_stream_positions.call_args.args[0]),3)

    def test_older_and_duplicate_updates_do_not_rewind_position(self):
        current = vessel()
        self.service.ingest([current],'BarentsWatch AIS')
        cursor = self.service.view()['cursor']
        self.service.ingest([vessel(seconds=-60,lon=20.),current],'BarentsWatch AIS')
        self.assertEqual(self.service.view()['cursor'],cursor)
        self.assertEqual(self.service.view()['vessels'][0]['lon'],current['lon'])

    def test_unauthorized_future_and_stale_timestamps_are_not_live(self):
        self.service.ingest([vessel(seconds=1000),vessel(seconds=-90000)],'BarentsWatch AIS')
        self.assertEqual(self.service.view()['total'],0)

    def test_expiry_and_unknown_cursor_force_full_replacement(self):
        self.service.ingest([vessel()],'BarentsWatch AIS')
        first = self.service.view()
        self.assertFalse(self.service.view('another-process:5')['delta'])
        self.assertFalse(self.service.view(self.service.epoch+':999999')['delta'])
        self.service.vessels[257000001]['ts']='2000-01-01T00:00:00Z'
        result = self.service.view(first['cursor'])
        self.assertFalse(result['delta'])
        self.assertEqual(result['vessels'],[])

    def test_connection_freshness_does_not_rewrite_report_timestamp(self):
        boat = vessel(seconds=-120)
        self.service.ingest([boat],'BarentsWatch AIS')
        self.service.lease_until=200
        self.service.phase='streaming'
        self.service.last_message=100
        self.assertTrue(self.service.view()['stream']['connected'])
        self.clock[0]=126
        self.assertFalse(self.service.view()['stream']['connected'])
        self.assertEqual(self.service.view()['vessels'][0]['ts'],boat['ts'])

    def test_retry_after_and_auth_failures_cannot_reconnect_in_a_loop(self):
        self.backend.retry_after_seconds = run.retry_after_seconds
        headers=Message();headers['Retry-After']='600'
        self.service.defer(urllib.error.HTTPError('https://ais',429,'limited',headers,None))
        self.assertEqual(self.service.retry_at,700)
        self.assertEqual(self.service.view()['stream']['retryInSeconds'],600)
        self.service.defer(urllib.error.HTTPError('https://ais',401,'denied',headers,None))
        self.backend.invalidate_ais_token.assert_called_once()
        self.assertEqual(self.service.retry_at,400)

    def test_regular_disconnects_exponentially_back_off(self):
        for delay in [5,10,20,40,80,120,120]:
            self.service.defer(ConnectionError())
            self.assertEqual(self.service.retry_at-self.clock[0],delay)

    def test_storage_failure_keeps_bounded_pending_data(self):
        self.service.ingest([vessel()],'BarentsWatch AIS')
        self.backend.persist_stream_positions.side_effect=OSError()
        with self.assertRaises(OSError):self.service.flush()
        self.assertEqual(len(self.service.pending),1)
        self.assertEqual(self.service.view()['total'],1)

    def test_live_filter_has_no_ship_type_role_name_or_speed_exclusions(self):
        args = run.ais_filter(stream=True)
        self.assertEqual(set(args),{'geometry','modelType','modelFormat','downsample'})
        self.assertFalse(args['downsample'])
        with patch.object(run,'barentswatch_token',return_value='test-token'), \
             patch.object(run.urllib.request,'urlopen',return_value=io.BytesIO()) as call:
            run.open_barentswatch_stream()
        request=call.call_args.args[0]
        self.assertEqual(request.get_method(),'POST')
        self.assertEqual(json.loads(request.data),args)

    def test_nationwide_snapshots_do_not_expand_the_live_stream_filter(self):
        latest = run.ais_filter()
        self.assertEqual(latest,{'modelType':'Full','modelFormat':'Json'})
        regional = run.ais_filter(nationwide=False)
        stream = run.ais_filter(stream=True)
        self.assertEqual(regional['geometry'],stream['geometry'])
        self.assertEqual(stream['geometry']['coordinates'],[
            [[15.5,68.5],[24.5,68.5],[24.5,71.2],[15.5,71.2],[15.5,68.5]]])

    def test_worker_shared_by_many_local_refreshes_and_stops_without_interest(self):
        backend=Mock()
        backend.recent_live_positions.return_value=[]
        backend.fetch_barentswatch.return_value=[]
        backend.parse_barentswatch_positions.side_effect=lambda data:(data,[])
        backend.persist_stream_positions.side_effect=lambda data:len(data)
        service=LiveAIS(backend)
        class Response:
            closed=False
            def __enter__(self):return self
            def __exit__(self,*args):self.closed=True
            def readline(self,size):
                time.sleep(.02)
                return (json.dumps(vessel())+'\n').encode()
        response=Response()
        backend.open_barentswatch_stream.return_value=response
        try:
            service.touch()
            end=time.monotonic()+2
            while service.messages<3 and time.monotonic()<end:time.sleep(.01)
            for i in range(20):service.touch();service.view()
            self.assertGreaterEqual(service.messages,3)
            self.assertEqual(backend.open_barentswatch_stream.call_count,1)
            self.assertEqual(backend.fetch_barentswatch.call_count,1)
            service.lease_until=0
            service.thread.join(timeout=1)
            self.assertFalse(service.thread.is_alive())
            self.assertTrue(response.closed)
        finally:
            service.stop()
            service.thread.join(timeout=1)

    def test_real_storage_only_records_received_reports_and_retains_newest(self):
        with tempfile.TemporaryDirectory() as folder,patch.object(run,'DB',Path(folder)/'test.sqlite3'), \
             patch.object(run,'schedule_live_maintenance'),patch.object(run,'STREAM_MAINTENANCE_AT',0),patch.object(run,'STREAM_HISTORY_TIMES',{}):
            current = dict(vessel(),source='BarentsWatch AIS')
            service=LiveAIS(run)
            service.ingest([current],'BarentsWatch AIS')
            service.flush()
            for i in range(5):service.view()
            run.persist_stream_positions([current])
            with run.connect() as con:
                self.assertEqual(con.execute('SELECT count(*) FROM positions').fetchone()[0],1)
            cached=run.recent_live_positions()
            self.assertEqual(cached[0]['ts'],current['ts'])
            self.assertEqual(cached[0]['course'],90.)

    def test_dense_messages_update_map_cache_without_overloading_training_history(self):
        with tempfile.TemporaryDirectory() as folder,patch.object(run,'DB',Path(folder)/'test.sqlite3'), \
             patch.object(run,'schedule_live_maintenance'),patch.object(run,'STREAM_HISTORY_TIMES',{}):
            updates=[dict(vessel(seconds=s,lon=21.94+s*.0001),source='BarentsWatch AIS') for s in [-35,-30,0]]
            run.persist_stream_positions(updates)
            with run.connect() as con:
                self.assertEqual(con.execute('SELECT count(*) FROM positions').fetchone()[0],2)
            self.assertEqual(run.recent_live_positions()[0]['ts'],updates[-1]['ts'])

    def test_outside_study_snapshot_is_cached_without_training_rows(self):
        with tempfile.TemporaryDirectory() as folder,patch.object(run,'DB',Path(folder)/'test.sqlite3'), \
             patch.object(run,'schedule_live_maintenance'),patch.object(run,'STREAM_HISTORY_TIMES',{}):
            core = dict(vessel(),source='BarentsWatch AIS',updateMode='stream')
            outside = dict(vessel(257000002,lat=60.39,lon=5.32),source='BarentsWatch AIS',updateMode='snapshot')
            self.assertEqual(run.persist_stream_positions([core,outside]),1)
            with run.connect() as con:
                self.assertEqual(con.execute('SELECT mmsi FROM positions').fetchall(),[(core['mmsi'],)])
            cached = {v['mmsi']:v for v in run.recent_live_positions()}
            self.assertEqual(set(cached),{core['mmsi'],outside['mmsi']})
            self.assertEqual(cached[outside['mmsi']]['ts'],outside['ts'])
            self.assertEqual(cached[outside['mmsi']]['source'],'BarentsWatch AIS')
            self.assertEqual(cached[outside['mmsi']]['updateMode'],'snapshot')
            self.assertNotIn(outside['mmsi'],run.STREAM_HISTORY_TIMES)

    def test_nationwide_snapshot_and_regional_stream_keep_delta_and_provenance(self):
        core = vessel()
        outside = vessel(257000002,lat=69.73,lon=30.04)
        self.backend.parse_barentswatch_positions.return_value=([core,outside],[])
        self.service.lease_until=1000
        with patch.object(self.service,'flush_async'):
            self.service._seed()
        first = self.service.view()
        self.assertEqual(first['total'],2)
        self.assertEqual({v['updateMode'] for v in first['vessels']},{'snapshot'})
        self.assertEqual(first['coverage']['streamBounds'],STREAM_BOUNDS)
        self.assertEqual(first['coverage']['snapshotScope'],'norway-open-ais')
        self.assertEqual(first['coverage']['snapshotIntervalSeconds'],180)
        self.assertEqual(first['coverage']['snapshotAt'],first['stream']['snapshotAt'])
        streamed = dict(core,lon=21.95,ts=vessel(seconds=5)['ts'])
        self.service.ingest([streamed],'BarentsWatch AIS',update_mode='stream')
        delta = self.service.view(first['cursor'])
        self.assertTrue(delta['delta'])
        self.assertEqual(delta['total'],2)
        self.assertEqual([v['mmsi'] for v in delta['vessels']],[core['mmsi']])
        self.assertEqual(delta['vessels'][0]['updateMode'],'stream')
        self.service.ingest([core,streamed,outside],'BarentsWatch AIS',update_mode='snapshot')
        self.assertEqual(self.service.view()['cursor'],delta['cursor'])
        self.assertEqual(self.service.view()['vessels'][1]['updateMode'],'snapshot')
        self.service.ingest([dict(outside,ts=vessel(seconds=5)['ts'])],
                            'BarentsWatch AIS',update_mode='stream')
        self.assertEqual(self.service.view()['vessels'][1]['updateMode'],'snapshot')

    def test_compact_messages_keep_snapshot_details_and_never_rewind_live_positions(self):
        current=vessel(callsign='TEST',length=24,destination='TROMSO',imo=123)
        self.service.ingest([current],'BarentsWatch AIS')
        self.service.ingest([vessel(seconds=5,lon=22.)],'BarentsWatch AIS')
        value=self.service.view()['vessels'][0]
        self.assertEqual((value['callsign'],value['length'],value['destination']),('TEST',24,'TROMSO'))
        self.service.ingest([vessel(seconds=-20,lon=19.,callsign='NEW DETAIL')],'BarentsWatch AIS')
        value=self.service.view()['vessels'][0]
        self.assertEqual(value['lon'],22.)
        self.assertEqual(value['callsign'],'NEW DETAIL')
        self.assertEqual(run.ais_filter(True)['modelType'],'Simple')
        self.assertEqual(run.ais_filter(False)['modelType'],'Full')

    def test_snapshot_cannot_block_live_and_short_reconnects_do_not_refetch_it(self):
        started=threading.Event();release=threading.Event()
        def snapshot():
            started.set();release.wait(2);return []
        self.backend.fetch_barentswatch.side_effect=snapshot
        self.backend.parse_barentswatch_positions.return_value=([],[])
        self.service.lease_until=1000
        try:
            self.service.seed_if_due()
            self.assertTrue(started.wait(1))
            self.service.seed_if_due()
            self.service.ingest([vessel()],'BarentsWatch AIS')
            self.assertEqual(self.service.view()['total'],1)
        finally:release.set();self.service.snapshot_thread.join(2)
        self.service.seed_if_due()
        self.backend.fetch_barentswatch.assert_called_once()
        self.assertEqual(self.service.snapshot_due,100+SNAPSHOT_SECONDS)
        self.clock[0] = self.service.snapshot_due-.1
        for _ in range(100):self.service.seed_if_due()
        self.backend.fetch_barentswatch.assert_called_once()

    def test_compressed_full_snapshot_and_offline_local_data(self):
        response=io.BytesIO(gzip.compress(json.dumps([{'mmsi':123}]).encode()))
        response.headers={'Content-Encoding':'gzip'}
        with patch.object(run,'barentswatch_token',return_value='test'),patch.object(run.urllib.request,'urlopen',return_value=response) as call:
            self.assertEqual(run.fetch_barentswatch(),[{'mmsi':123}])
            self.assertEqual(call.call_args.args[0].headers['Accept-encoding'],'gzip')
            self.assertNotIn('geometry',json.loads(call.call_args.args[0].data))
        with patch.object(run,'LIVE_STREAM',self.service),patch.object(run,'INTERNET_AVAILABLE',True),patch.object(run,'load_live') as network:
            self.service.ingest([vessel()],'BarentsWatch AIS')
            result=run.live_view(online=False)
            self.assertEqual(len(result['vessels']),1)
            self.assertEqual(result['stream']['state'],'offline')
            network.assert_not_called()


    def test_slow_storage_cannot_hold_up_new_vessels(self):
        blocked=threading.Event();release=threading.Event()
        backend=Mock()
        backend.recent_live_positions.return_value=[]
        backend.fetch_barentswatch.return_value=[]
        backend.parse_barentswatch_positions.side_effect=lambda data:(data,[])
        def persist(data):
            blocked.set();release.wait(2);return len(data)
        backend.persist_stream_positions.side_effect=persist
        service=LiveAIS(backend)
        class Response:
            count=0
            def __enter__(self):return self
            def __exit__(self,*args):pass
            def readline(self,n):
                self.count+=1
                if self.count>2:
                    service.stop_event.wait(.05)
                    return b'\n'
                return (json.dumps(vessel(257000000+self.count))+'\n').encode()
        response=Response();backend.open_barentswatch_stream.return_value=response
        try:
            service.touch();self.assertTrue(blocked.wait(1))
            deadline=time.monotonic()+.5
            while service.view()['total']<2 and time.monotonic()<deadline:time.sleep(.01)
            self.assertEqual(service.view()['total'],2)
            self.assertTrue(service.healthy())
        finally:
            service.stop();release.set();service.thread.join(2)
            writer=getattr(service,'flush_thread',None)
            if writer:writer.join(2)
        saved=[v['mmsi'] for call in backend.persist_stream_positions.call_args_list for v in call.args[0]]
        self.assertEqual(set(saved),{257000001,257000002})

    def test_busy_storage_queue_keeps_each_vessel_when_coalesced(self):
        self.service.ingest([vessel(257999999)],'BarentsWatch AIS')
        for n in range(5100):
            self.service.ingest([vessel(257000001,lon=21+n*.00001)],'BarentsWatch AIS')
        self.assertLess(len(self.service.pending),5000)
        self.assertEqual({v['mmsi'] for v in self.service.pending},{257999999,257000001})
        self.assertEqual(self.service.view()['total'],2)

    def test_cache_loading_is_explicit_and_atomic(self):
        blocked=threading.Event();release=threading.Event()
        backend=Mock()
        def cached():
            blocked.set();release.wait(2);return [vessel(),vessel(257000002)]
        backend.recent_live_positions.side_effect=cached
        service=LiveAIS(backend)
        try:
            service.touch();self.assertTrue(blocked.wait(1))
            self.assertFalse(service.view()['complete'])
        finally:
            service.stop();release.set();service.thread.join(2)
            service.cache_thread.join(2)
        self.assertTrue(service.view()['complete'])
        self.assertEqual(service.view()['total'],2)


class CompressedStreamTest(unittest.TestCase):
    def test_first_message_returns_without_waiting_for_full_read_buffer(self):
        encoder=zlib.compressobj(wbits=16+zlib.MAX_WBITS)
        first=encoder.compress(b'{"mmsi":1}\n')+encoder.flush(zlib.Z_SYNC_FLUSH)
        second=encoder.compress(b'{"mmsi":2}\n')+encoder.flush()
        class Raw:
            headers={'Content-Encoding':'gzip'}
            calls=0
            def read1(self,n):
                self.calls+=1
                return first if self.calls==1 else second if self.calls==2 else b''
            def close(self):pass
        raw=Raw();reader=StreamResponse(raw)
        self.assertEqual(reader.readline(65536),b'{"mmsi":1}\n')
        self.assertEqual(raw.calls,1)
        self.assertEqual(reader.readline(65536),b'{"mmsi":2}\n')
        self.assertEqual(reader.readline(65536),b'')
    def test_arbitrary_compressed_chunk_boundaries_preserve_lines(self):
        payload=b'first\nsecond\nthird\n'
        data=gzip.compress(payload)
        class Raw:
            headers={'Content-Encoding':'gzip'}
            chunks=iter(bytes([b]) for b in data)
            def read1(self,n):return next(self.chunks,b'')
            def close(self):pass
        reader=StreamResponse(Raw())
        self.assertEqual(b''.join(reader.readline(65536) for _ in range(3)),payload)
    def test_decompressed_line_memory_is_bounded(self):
        raw=io.BytesIO(gzip.compress(b'x'*100000+b'\n'));raw.headers={'Content-Encoding':'gzip'}
        reader=StreamResponse(raw)
        self.assertEqual(len(reader.readline(65537)),65537)
        self.assertLessEqual(len(reader.buffer),65537)
        self.assertEqual(len(reader.readline(65537)),34464)
    def test_uncompressed_and_concatenated_gzip_are_supported(self):
        with StreamResponse(io.BytesIO(b'plain\n')) as reader:self.assertEqual(reader.readline(65536),b'plain\n')
        raw=io.BytesIO(gzip.compress(b'one\n')+gzip.compress(b'two\n'));raw.headers={'Content-Encoding':'gzip'}
        with StreamResponse(raw) as reader:
            self.assertEqual(reader.readline(65536),b'one\n')
            self.assertEqual(reader.readline(65536),b'two\n')


if __name__ == '__main__':unittest.main()
