"""Run the shared WhaleSpotter backend inside the phone process."""
import os
import secrets
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer

_server = None
_start_lock = threading.Lock()


def start(private_root):
    global _server
    with _start_lock:
        if _server is None:
            os.environ['WHALESPOTTER_ROOT'] = private_root
            if private_root not in sys.path:
                sys.path.insert(0, private_root)
            import run
            run.connect().close()
            _server = ThreadingHTTPServer(('127.0.0.1', 0), run.Handler)
            _server.session_token = secrets.token_urlsafe(32)
            threading.Thread(target=_server.serve_forever, daemon=True).start()

            def background():
                run.FORECAST_READY.wait(timeout=120)
                time.sleep(15)
                run.environmental_loop()
            threading.Thread(target=background, daemon=True).start()
        return f'{_server.server_port}:{_server.session_token}'


def daily_collect(private_root):
    start(private_root)
    import run
    import backfill_kystdatahuset
    today = datetime.now(timezone.utc).date()
    run.environment_tick()
    with run.connect() as con:
        completed_today = con.execute("SELECT completed_at FROM maintenance_state WHERE task='daily'").fetchone()
    if completed_today and datetime.fromisoformat(completed_today[0]).date() >= today:
        return
    latest = today - timedelta(days=3)
    with run.connect() as con:
        try:
            row = con.execute('''SELECT MAX(last_day) FROM historic_fetches
                WHERE source=?''', (backfill_kystdatahuset.SOURCE,)).fetchone()
            completed = datetime.fromisoformat(row[0]).date() if row and row[0] else None
        except Exception:
            completed = None
    first = (max(today-timedelta(days=30), completed-timedelta(days=1))
             if completed and (latest-completed).days <= 14
             else latest-timedelta(days=6))
    if first <= latest:
        backfill_kystdatahuset.backfill(first,latest,delay=3,max_requests=11)
    try:
        run.load_live()
    except Exception:
        pass
    run.daily_maintenance(include_history=False)
