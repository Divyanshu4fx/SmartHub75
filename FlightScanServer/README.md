# FlightRadarServer

A small Flask service for a Raspberry Pi that watches the sky above your location using FlightRadar24 data and pushes the nearest aircraft to your ESP32 wall clock / LED matrix as JSON.

## 1. What it does

FlightRadarServer runs a background worker that repeats this loop:

1. Builds a bounding box of `RADIUS_METERS` around `LATITUDE` / `LONGITUDE`.
2. Asks FlightRadar24 for all flights inside that box.
3. If at least one flight is found, takes the first one, fetches its details (route, aircraft type), classifies the aircraft (Turbofan, Turboprop, Piston, Helicopter or Unknown) and sends a JSON payload to the ESP32 with an HTTP POST.
4. Sleeps, then repeats.

A web page on port 5000 shows status, the last detected flight and a live log. A small REST API lets you start, stop and query the worker.

```
 FlightRadar24  <--HTTPS--  Raspberry Pi (FlightRadarServer)  --HTTP POST /flight-->  ESP32 wall clock
                              Flask :5000  (web UI + REST API)                          http://smartmatrix.local/flight
```

## 2. Requirements

**Hardware**

- A Raspberry Pi (or any always-on Linux machine) on the same network as the ESP32.
- Your ESP32 wall clock, running firmware that accepts `POST /flight` with a JSON body (see section 7).

**Software**

- Python 3.9 or newer
- `python3-venv`
- Python packages: `flask`, `requests`, `FlightRadarAPI`
- mDNS on the Pi (`avahi-daemon`) so `smartmatrix.local` resolves. Raspberry Pi OS includes it by default.

## 3. Installation

```bash
# 1. Create the project folder
mkdir -p ~/Desktop/Projects/FlightRadarServer
cd ~/Desktop/Projects/FlightRadarServer

# 2. Put api_server.py and start_api.sh here, then create a virtual environment
python3 -m venv .venv
source .venv/bin/activate

# 3. Install dependencies
pip install flask requests FlightRadarAPI

# 4. Make the launcher executable
chmod +x start_api.sh
```

If `from FlightRadarAPI import FlightRadar24API` fails with an import error, check the installed version (`pip show FlightRadarAPI`). Some releases expose the module as `FlightRadar24` instead; adjust the import line at the top of `api_server.py` to match.

### The launcher script

`start_api.sh` activates the virtual environment and runs the server:

```bash
#!/bin/bash
source /home/omen-pi/Desktop/Projects/FlightRadarServer/.venv/bin/activate
/home/omen-pi/Desktop/Projects/FlightRadarServer/.venv/bin/python /home/omen-pi/Desktop/Projects/FlightRadarServer/api_server.py
```

Important: `LOG_FILE = "logs.txt"` is a relative path, so the log is written to whichever directory you start the script from. Add `cd /home/omen-pi/Desktop/Projects/FlightRadarServer` as the second line of the script, or set `LOG_FILE` to an absolute path, so the log always lands in the project folder.

## 4. Configuration

All settings are constants near the top of `api_server.py`.

| Setting | Default | Meaning |
| --- | --- | --- |
| `LATITUDE`, `LONGITUDE` | your home coordinates | Centre of the area to watch |
| `RADIUS_METERS` | `3000` | Radius of the watched area. Larger means more flights and more false positives |
| `SLEEP_MIN`, `SLEEP_MAX` | `45`, `70` | Random delay in seconds between checks when nothing is overhead |
| `DETECTION_COOLDOWN` | `300` | Pause in seconds after a flight is detected, and after a soft block |
| `ESP32_URL` | `http://smartmatrix.local/flight` | Endpoint on the ESP32. Use its IP address if mDNS is unreliable |
| `LOG_FILE` | `logs.txt` | Log file path |

To adapt it to another location, change the coordinates and radius, then restart.

## 5. Running it

### Manual start

```bash
./start_api.sh
```

Then open `http://<pi-ip>:5000/` in a browser. Opening the page also starts the worker if it is not already running.

### Start automatically on boot (crontab)

Open your crontab:

```bash
crontab -e
```

Add these two lines at the bottom, then save:

```bash
@reboot sleep 30 && cd /home/omen-pi/Desktop/Projects/FlightRadarServer && ./start_api.sh >> cron.log 2>&1
@reboot sleep 45 && curl -s http://localhost:5000/api/start > /dev/null
```

The first line starts the server 30 seconds after boot (time for Wi-Fi and mDNS to come up) and runs from the project folder, so `logs.txt` lands there. The second line starts the polling worker, because the worker only starts when `/`, `/start` or `/api/start` is called.

Check it with `crontab -l`, reboot, wait a minute, then run `curl http://localhost:5000/api/status`. If it did not start, look at `cron.log`.

## 6. Usage

### Web UI

| URL | Purpose |
| --- | --- |
| `/` | Dashboard: status, cycle count, API calls, latency, last flight, last error, last 50 log lines. Refreshes every 5 seconds |
| `/start` | Start the worker and return to the dashboard |
| `/stop` | Stop the worker and return to the dashboard |

### REST API

| Endpoint | Methods | Returns |
| --- | --- | --- |
| `/api/status` | GET | Full state as JSON |
| `/api/start` | GET, POST | `{success, message, status}` |
| `/api/stop` | GET, POST | `{success, message, status}` |

Example:

```bash
curl http://<pi-ip>:5000/api/status
curl -X POST http://<pi-ip>:5000/api/stop
```

### Status values

- `RUNNING`: worker thread is active.
- `STOPPED`: worker is not running (initial state, or after a stop).
- `BLOCKED`: reserved for a hard block, but currently disabled in the code (the line is commented out). A soft block only logs a message, records `blocked_at` and pauses for the cooldown.

### Timing behaviour

- No flight overhead: next check after a random 45 to 70 seconds.
- Flight detected: payload is sent, then the worker pauses 300 seconds before checking again.
- Error containing 429, 403, Blocked, Captcha or Too Many Requests: logs a soft block and pauses 300 seconds.
- Any other error: logged, then the normal random delay applies.

Each detection cycle costs 3 API calls (bounds, flight list, flight details); a quiet cycle costs 2.

## 7. ESP32 integration

The server sends `POST` to `ESP32_URL` with `Content-Type: application/json` and a 5 second timeout. Your firmware must expose `/flight` and parse this body:

```json
{
  "callsign": "AIC101",
  "aircraft_code": "A320",
  "aircraft_model": "Airbus A320-214",
  "aircraft_category": "Turbofan",
  "origin_iata": "DEL",
  "origin_icao": "VIDP",
  "origin_name": "Indira Gandhi International Airport",
  "destination_iata": "BOM",
  "destination_icao": "VABB",
  "destination_name": "Chhatrapati Shivaji Maharaj International Airport",
  "altitude": 2400,
  "ground_speed": 160
}
```

Field notes:

- `aircraft_category` is one of `Turbofan`, `Turboprop`, `Piston`, `Helicopter`, `Unknown`. It comes from the built-in ICAO lookup table, then a keyword heuristic on the model text.
- Any airport or aircraft field the API cannot supply is sent as `"N/A"`, so your display code should handle that string.
- `altitude` is in feet and `ground_speed` in knots, as reported by FlightRadar24.
- Respond quickly with HTTP 200. The server only logs the status code and does not retry.

Minimal handler sketch (Arduino, ESP32 `WebServer` and ArduinoJson; adapt to your existing wall clock code):

```cpp
server.on("/flight", HTTP_POST, []() {
  JsonDocument doc;
  if (deserializeJson(doc, server.arg("plain"))) {
    server.send(400, "text/plain", "bad json");
    return;
  }
  String callsign = doc["callsign"] | "N/A";
  String category = doc["aircraft_category"] | "Unknown";
  // store the values and let your display loop show them for a while
  server.send(200, "text/plain", "ok");
});
```

Tip: keep the handler short and set a flag. Do the drawing in your main loop so the matrix refresh is not blocked.

## 8. Risks and limitations

### Unofficial data source

`FlightRadarAPI` is a community library that talks to FlightRadar24's private web endpoints. It is not an official, supported API.

- FlightRadar24's terms restrict automated and commercial use. Keep this for personal, non-commercial, low-volume use only.
- Endpoints or response formats can change without notice and break the project. If it suddenly stops working, update the library first (`pip install -U FlightRadarAPI`).
- Aggressive polling can get your IP rate-limited or blocked. The random 45 to 70 second delay and 5 minute cooldown exist to avoid this. Do not lower them casually.
- For anything reliable or commercial, use FlightRadar24's official paid API, or a local ADS-B receiver (for example RTL-SDR with dump1090), which has no rate limits and no third-party dependency.

## 9. Troubleshooting

| Symptom | Likely cause and fix |
| --- | --- |
| Dashboard says `STOPPED` | Worker has not been started. Open `/` or call `/api/start`, or add `start_driver()` before `app.run` |
| `ImportError` for `FlightRadarAPI` | Package not installed in the venv, or the module name differs by version. Run `pip show FlightRadarAPI` |
| `Failed to send data to ESP32` | ESP32 offline, wrong URL, or `smartmatrix.local` not resolving. Test with `curl -X POST -H 'Content-Type: application/json' -d '{}' http://smartmatrix.local/flight`, then try the IP address |
| HTTP 404 from the ESP32 | Firmware has no `/flight` route, or it is registered for GET only |
| Repeated `SOFT BLOCK DETECTED` | Rate limited. Stop the service for a few hours, then increase `SLEEP_MIN` and `SLEEP_MAX` |
| Cycles OK but never any flights | Radius too small, wrong coordinates (check latitude and longitude are not swapped), or genuinely quiet skies. Try a larger radius to confirm |
| `logs.txt` appears in the wrong folder | Script started from a different directory. Use `cd` in `start_api.sh` or an absolute `LOG_FILE` |
| Dashboard shows an old flight | `last_detected_flight` is only updated on a new detection; it is not cleared when the plane leaves |
