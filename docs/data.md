# Data and scoring

| Source | Use |
| --- | --- |
| [Norwegian Coastal Administration](https://www.kystverket.no/en/sea-transport-and-ports/ais/access-to-ais-data/) and [BarentsWatch](https://developer.barentswatch.no/docs/AIS/live-ais-api/) | Public AIS positions. BarentsWatch streaming is optional. Both feeds can miss boats. |
| [MET Norway](https://www.met.no/en/free-meteorological-data/licensing-and-crediting) | NorKyst ocean conditions and MyWaveWAM coastal waves. The bundled grids map model cells to the coast. |
| [EMODnet Bathymetry](https://emodnet.ec.europa.eu/en/bathymetry) | Bathymetry and derived terrain grids. These use EMODnet Bathymetry Consortium data. [EMODnet terms](https://emodnet.ec.europa.eu/en/terms-use-emodnet-online-services-data-and-data-products) |
| [OpenStreetMap contributors](https://www.openstreetmap.org/copyright) | Basemap tiles and harbour locations. The harbour data is available under ODbL. |
| [Norges Sildesalgslag](https://www.sildelaget.no/no/kart/) | Reported herring catches. Each catch is located to a reporting area. |
| [Global Fishing Watch](https://globalfishingwatch.org/our-apis/documentation/docs/license-rate-limits) | Optional delayed fishing effort data. The standard free licence limits use to noncommercial purposes. |
| [NOAA WOA23](https://www.ncei.noaa.gov/access/world-ocean-atlas-2023/) and [ESA OC-CCI](https://www.oceancolour.org/) | Background oxygen and chlorophyll where available. |

The app compares water cells using coast and seabed features, forecast currents and waves, herring surveys and catches, saved whale reports, and vessel behaviour. Harbour stops are excluded from encounter evidence. Boat movement can reflect tourism, weather or waiting. It provides an indirect signal with limited weight.

The default colour scale ranks scores within the current view. Use **Fixed score scale** to compare the same scale across times. Selecting a cell shows the score and its components. Areas without fresh ocean data can still use seabed and seasonal evidence. Forecast coverage depends on the available inputs.

Historical learning uses local tracks. It tests whether boats slowed or circled in areas they visited. Unvisited water stays unknown. The result is an experimental search index. [Survey and model references](../data/habitat_evidence.json)

This product uses EMODnet data products owned by the EU under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Ocean and wave data are from MET Norway. AIS comes from the Norwegian Coastal Administration under the [Norwegian Licence for Open Government Data](https://data.norge.no/nlod/en/).
