# WhaleSpotter

A local map for exploring where to look for humpback whales and orcas along Norway's coast. Built as a hobby project with AI coding tools.

![WhaleSpotter map around the fjords of northern Norway](docs/map.png)

## Get started

**Computer.** Clone the repository and run it with Python 3.10 or newer. The app opens in your browser at [127.0.0.1:8765](http://127.0.0.1:8765).

```sh
git clone https://github.com/CarlAlbertCode/WhaleSpotter.git
cd WhaleSpotter
python run.py
```

**Android.** Download the APK from [Releases](https://github.com/CarlAlbertCode/WhaleSpotter/releases/latest). The app runs on the phone. Internet is needed to load new maps and data.

## Use the map

- Pan and zoom to pick an area, then move the time slider to explore up to 24 hours ahead.
- Tap coloured water to see what contributed to the score. Turn on **Best spots only** in **Layers** to narrow the view.
- Tap a boat to see its last reported position and time. Tap **Report whale** to save your own observation.
- Choose **English** or **Norsk** from the menu.

Public AIS and ocean data work without an account. You can enter your own BarentsWatch or Global Fishing Watch credentials in **Data connections**. Each credential is stored locally and used with its own provider.

Whale reports and saved tracks stay on your device. There is no WhaleSpotter server or usage tracking. Map and data providers receive your IP address and the queries for their own data. AIS file import and evidence export are available on desktop.

The heatmap ranks areas using habitat, ocean conditions, prey evidence and recent activity. The score is experimental and has no measured accuracy for finding whales. Use official charts for navigation.

[How the map uses data](docs/data.md)

## Build and test

The browser app uses Python's standard library and plain JavaScript. To build for Android, use JDK 17, Android SDK 35 and Python 3.10. From `android/`, run `./gradlew :app:assembleDebug` (Windows: `gradlew.bat :app:assembleDebug`). The APK is in `app/build/outputs/apk/debug/`.

```sh
python -m unittest discover -s tests -q
node --test tests/*.test.cjs
```
