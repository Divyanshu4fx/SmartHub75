import time
import datetime
import threading
import random
import requests
from flask import Flask, render_template_string, jsonify, redirect, url_for
from FlightRadarAPI import FlightRadar24API

app = Flask(__name__)

# Config
LATITUDE = 0.0
LONGITUDE = 0.0
RADIUS_METERS = 3000
SLEEP_MIN = 45
SLEEP_MAX = 70
DETECTION_COOLDOWN = 300  # 5 minutes cooldown
ESP32_URL = "http://smartmatrix.local/flight"  # Replace with your ESP32 IP address/endpoint
LOG_FILE = "logs.txt"

# State Tracking
worker_thread = None
stop_event = threading.Event()

state = {
    "status": "STOPPED",  # STOPPED, RUNNING, BLOCKED
    "start_time": None,
    "total_cycles": 0,
    "total_api_calls": 0,
    "latest_latency": 0.0,
    "last_error": None,
    "blocked_at": None,
    "last_detected_flight": None
}

# --- Aircraft Classification Table ---
ICAO_CATEGORY_MAP = {
    # Turbofan / Jet
    "A318": "Turbofan", "A319": "Turbofan", "A320": "Turbofan", "A321": "Turbofan",
    "A20N": "Turbofan", "A21N": "Turbofan", "A332": "Turbofan", "A333": "Turbofan",
    "A338": "Turbofan", "A339": "Turbofan", "A343": "Turbofan", "A345": "Turbofan",
    "A346": "Turbofan", "A359": "Turbofan", "A35K": "Turbofan", "A388": "Turbofan",
    "B737": "Turbofan", "B738": "Turbofan", "B739": "Turbofan", "B37M": "Turbofan",
    "B38M": "Turbofan", "B39M": "Turbofan", "B744": "Turbofan", "B748": "Turbofan",
    "B752": "Turbofan", "B753": "Turbofan", "B762": "Turbofan", "B763": "Turbofan",
    "B764": "Turbofan", "B772": "Turbofan", "B773": "Turbofan", "B77W": "Turbofan",
    "B77L": "Turbofan", "B788": "Turbofan", "B789": "Turbofan", "B78X": "Turbofan",
    "E170": "Turbofan", "E190": "Turbofan", "E195": "Turbofan", "E290": "Turbofan",
    "CRJ2": "Turbofan", "CRJ7": "Turbofan", "CRJ9": "Turbofan", "BCS1": "Turbofan",
    "BCS3": "Turbofan", "GLF5": "Turbofan", "GLF6": "Turbofan", "C56X": "Turbofan",

    # Turboprop
    "AT43": "Turboprop", "AT45": "Turboprop", "AT72": "Turboprop", "AT75": "Turboprop", "AT76": "Turboprop",
    "DH8A": "Turboprop", "DH8B": "Turboprop", "DH8C": "Turboprop", "DH8D": "Turboprop", "C208": "Turboprop",
    "PC12": "Turboprop", "B350": "Turboprop", "BE20": "Turboprop", "B190": "Turboprop", "E120": "Turboprop",
    "JS31": "Turboprop", "JS41": "Turboprop", "D328": "Turboprop", "AN24": "Turboprop", "AN26": "Turboprop",

    # Piston
    "C150": "Piston", "C152": "Piston", "C172": "Piston", "C182": "Piston", "C206": "Piston",
    "PA28": "Piston", "PA34": "Piston", "PA44": "Piston", "SR20": "Piston", "SR22": "Piston",
    "DA40": "Piston", "DA42": "Piston", "BE36": "Piston", "BE58": "Piston", "M20P": "Piston",

    # Helicopter
    "R22": "Helicopter", "R44": "Helicopter", "R66": "Helicopter", "EC35": "Helicopter", "EC45": "Helicopter",
    "EC55": "Helicopter", "H125": "Helicopter", "H130": "Helicopter", "H135": "Helicopter", "H145": "Helicopter",
    "H160": "Helicopter", "H175": "Helicopter", "AS50": "Helicopter", "AS55": "Helicopter", "B06": "Helicopter",
    "B407": "Helicopter", "B412": "Helicopter", "B429": "Helicopter", "A109": "Helicopter", "AW139": "Helicopter",
    "S76": "Helicopter", "S92": "Helicopter", "MI8": "Helicopter", "MI17": "Helicopter"
}

def log_message(msg):
    timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    formatted = f"[{timestamp}] {msg}"
    print(formatted)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(formatted + "\n")
        f.flush()

def classify_aircraft(icao_code, model_text):
    """Determines aircraft type/engine category based on ICAO code or model description."""
    if icao_code in ICAO_CATEGORY_MAP:
        return ICAO_CATEGORY_MAP[icao_code]
    
    # Fallback heuristic rules
    text = f"{icao_code} {model_text}".lower()
    if any(k in text for k in ["copter", "rotor", "robinson", "eurocopter", "sikorsky", "bell ", "agusta", "airbus helicopters"]):
        return "Helicopter"
    elif any(k in text for k in ["turboprop", "dash 8", "atr", "king air", "caravan", "pilatus pc-12"]):
        return "Turboprop"
    elif any(k in text for k in ["skyhawk", "piper", "cherokee", "cirrus", "diamond da", "piston", "cessna 172"]):
        return "Piston"
    elif any(k in text for k in ["boeing", "airbus", "embraer", "bombardier", "gulfstream", "jet", "crj", "erj"]):
        return "Turbofan"
    
    return "Unknown"

def send_to_esp32(payload):
    """Sends JSON flight payload to ESP32 over HTTP POST."""
    try:
        response = requests.post(ESP32_URL, json=payload, timeout=5)
        print(payload)
        log_message(f"ESP32 Payload Sent | HTTP Status: {response.status_code}")
    except Exception as e:
        log_message(f"Failed to send data to ESP32: {str(e)}")

def parse_flight_details(flight, details):
    """Extracts airport codes (IATA/ICAO) and categorizes aircraft engine/type."""
    airport_info = details.get("airport", {}) if isinstance(details, dict) else {}
    origin_info = airport_info.get("origin", {}) or {}
    dest_info = airport_info.get("destination", {}) or {}
    aircraft_info = details.get("aircraft", {}) or {}

    # Extract Airport IATA and ICAO Codes
    origin_code_dict = origin_info.get("code", {}) or {}
    dest_code_dict = dest_info.get("code", {}) or {}

    origin_iata = origin_code_dict.get("iata") or getattr(flight, "origin_airport_iata", "N/A")
    origin_icao = origin_code_dict.get("icao") or getattr(flight, "origin_airport_icao", "N/A")
    origin_name = origin_info.get("name") or origin_info.get("position", {}).get("region", {}).get("city") or origin_iata

    dest_iata = dest_code_dict.get("iata") or getattr(flight, "destination_airport_iata", "N/A")
    dest_icao = dest_code_dict.get("icao") or getattr(flight, "destination_airport_icao", "N/A")
    dest_name = dest_info.get("name") or dest_info.get("position", {}).get("region", {}).get("city") or dest_iata

    # Aircraft Model & Code
    aircraft_code = aircraft_info.get("model", {}).get("code") or getattr(flight, "aircraft_code", "N/A")
    aircraft_model = aircraft_info.get("model", {}).get("text") or aircraft_code
    aircraft_category = classify_aircraft(aircraft_code, aircraft_model)

    return {
        "callsign": flight.callsign if getattr(flight, "callsign", None) else "N/A",
        "aircraft_code": aircraft_code,
        "aircraft_model": aircraft_model,
        "aircraft_category": aircraft_category,  # Turbofan / Jet, Turboprop, Piston, Helicopter
        "origin_iata": origin_iata,
        "origin_icao": origin_icao,
        "origin_name": origin_name,
        "destination_iata": dest_iata,
        "destination_icao": dest_icao,
        "destination_name": dest_name,
        "altitude": getattr(flight, "altitude", 0),
        "ground_speed": getattr(flight, "ground_speed", 0)
    }

def monitor_worker():
    global state
    fr_api = FlightRadar24API()
    state["status"] = "RUNNING"
    state["start_time"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    state["last_error"] = None
    log_message("=== FlightRadar24 API Service Started ===")

    while not stop_event.is_set():
        cycle_start = time.time()
        state["total_cycles"] += 1
        calls_in_cycle = 0
        flight_detected = False

        try:
            bounds = fr_api.get_bounds_by_point(LATITUDE, LONGITUDE, RADIUS_METERS)
            calls_in_cycle += 1

            flights = fr_api.get_flights(bounds=bounds)
            calls_in_cycle += 1

            if flights:
                flight_detected = True
                target_flight = flights[0]
                
                details = fr_api.get_flight_details(target_flight)
                calls_in_cycle += 1

                payload = parse_flight_details(target_flight, details)
                state["last_detected_flight"] = payload

                log_message(
                    f"FLIGHT DETECTED: {payload['callsign']} | Type: {payload['aircraft_model']} ({payload['aircraft_category']}) | "
                    f"From: {payload['origin_iata']}/{payload['origin_icao']} -> To: {payload['destination_iata']}/{payload['destination_icao']}"
                )
                
                send_to_esp32(payload)

            latency = round(time.time() - cycle_start, 2)
            state["total_api_calls"] += calls_in_cycle
            state["latest_latency"] = latency

            log_message(
                f"Cycle #{state['total_cycles']} OK | Calls: {calls_in_cycle} | "
                f"Flights Found: {len(flights)} | Latency: {latency}s"
            )

        except Exception as e:
            latency = round(time.time() - cycle_start, 2)
            state["total_api_calls"] += calls_in_cycle
            err_str = str(e)
            state["last_error"] = err_str

            log_message(f"Cycle #{state['total_cycles']} ERROR | Calls: {calls_in_cycle} | Details: {err_str}")

            if any(code in err_str for code in ["429", "403", "Blocked", "Captcha", "Too Many Requests"]):
                #state["status"] = "BLOCKED"
                state["blocked_at"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                log_message(f"*** SOFT BLOCK DETECTED at {state['blocked_at']} Pausing API requests for 5 minutes***")
                sleep_duration = DETECTION_COOLDOWN
                stop_event.wait(timeout=sleep_duration)
                continue

        if flight_detected:
            sleep_duration = DETECTION_COOLDOWN
            log_message(f"Cooldown initiated. Pausing API requests for 5 minutes ({DETECTION_COOLDOWN}s).")
        else:
            sleep_duration = random.uniform(SLEEP_MIN, SLEEP_MAX)
            log_message(f"Next check in {round(sleep_duration, 1)} seconds.")

        stop_event.wait(timeout=sleep_duration)

    if state["status"] != "BLOCKED":
        state["status"] = "STOPPED"
    log_message("=== FlightRadar24 API Service Stopped ===")

def start_driver():
    global worker_thread, stop_event
    if state["status"] != "RUNNING":
        stop_event.clear()
        worker_thread = threading.Thread(target=monitor_worker, daemon=True)
        worker_thread.start()
        return True
    return False

def stop_driver():
    global stop_event
    if state["status"] == "RUNNING":
        stop_event.set()
        return True
    return False

# --- REST API ---

@app.route('/api/status', methods=['GET'])
def api_status():
    return jsonify(state)

@app.route('/api/start', methods=['GET', 'POST'])
def api_start():
    started = start_driver()
    return jsonify({
        "success": started,
        "message": "Driver started" if started else "Driver already running",
        "status": state["status"]
    })

@app.route('/api/stop', methods=['GET', 'POST'])
def api_stop():
    stopped = stop_driver()
    return jsonify({
        "success": stopped,
        "message": "Driver stop signal sent" if stopped else "Driver not running",
        "status": state["status"]
    })

# --- Web UI ---

HTML_TEMPLATE = """
<!DOCTYPE html>
<html>
<head>
    <title>FlightRadar24 Driver Control</title>
    <meta http-equiv="refresh" content="5">
    <style>
        body { font-family: Arial, sans-serif; margin: 30px; background: #1e1e2e; color: #cdd6f4; }
        .card { background: #313244; padding: 20px; border-radius: 8px; margin-bottom: 20px; }
        .status-RUNNING { color: #a6e3a1; font-weight: bold; }
        .status-STOPPED { color: #f38ba8; font-weight: bold; }
        .status-BLOCKED { color: #fab387; font-weight: bold; }
        .btn { padding: 10px 20px; border: none; border-radius: 4px; cursor: pointer; text-decoration: none; color: white; display: inline-block; }
        .btn-start { background: #a6e3a1; color: #11111b; }
        .btn-stop { background: #f38ba8; color: #11111b; }
        textarea { width: 100%; height: 250px; background: #11111b; color: #a6e3a1; border: 1px solid #45475a; font-family: monospace; }
    </style>
</head>
<body>
    <h1>FlightRadar24 Driver & ESP32 Forwarder</h1>
    
    <div class="card">
        <h2>Status: <span class="status-{{ state.status }}">{{ state.status }}</span></h2>
        <p><strong>Started At:</strong> {{ state.start_time or 'N/A' }}</p>
        <p><strong>Total Cycles:</strong> {{ state.total_cycles }}</p>
        <p><strong>Total API Calls Executed:</strong> {{ state.total_api_calls }}</p>
        <p><strong>Last Cycle Latency:</strong> {{ state.latest_latency }}s</p>
        {% if state.last_detected_flight %}
            <p><strong>Last Flight:</strong> {{ state.last_detected_flight.callsign }} | {{ state.last_detected_flight.aircraft_model }} ({{ state.last_detected_flight.aircraft_category }})</p>
            <p><strong>Route:</strong> {{ state.last_detected_flight.origin_iata }} ({{ state.last_detected_flight.origin_icao }}) &rarr; {{ state.last_detected_flight.destination_iata }} ({{ state.last_detected_flight.destination_icao }})</p>
        {% endif %}
        {% if state.blocked_at %}
            <p style="color: #fab387;"><strong>Soft Block Triggered At:</strong> {{ state.blocked_at }}</p>
        {% endif %}
        {% if state.last_error %}
            <p style="color: #f38ba8;"><strong>Last Exception:</strong> {{ state.last_error }}</p>
        {% endif %}

        <br>
        {% if state.status != 'RUNNING' %}
            <a href="/start" class="btn btn-start">Start</a>
        {% else %}
            <a href="/stop" class="btn btn-stop">Stop</a>
        {% endif %}
    </div>

    <div class="card">
        <h3>Live Log Output</h3>
        <textarea readonly>{{ logs }}</textarea>
    </div>
</body>
</body>
</html>
"""

@app.route('/')
def index():
    log_content = ""
    try:
        with open(LOG_FILE, "r", encoding="utf-8") as f:
            log_content = "".join(f.readlines()[-50:])
    except FileNotFoundError:
        log_content = "Log file not created yet."
    start_driver()
    return render_template_string(HTML_TEMPLATE, state=state, logs=log_content)

@app.route('/start')
def web_start():
    start_driver()
    return redirect(url_for('index'))

@app.route('/stop')
def web_stop():
    stop_driver()
    return redirect(url_for('index'))

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000)