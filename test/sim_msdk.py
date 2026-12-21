import time, urllib.request, json

lat, lon = 13.8602, 120.9348
for i in range(60):
    payload = json.dumps({
        "source": "msdk_v4",
        "lat": round(lat + i * 0.00005, 7),
        "lon": round(lon + i * 0.00004, 7),
        "alt": 42.5,
        "heading": 45.0,
        "speed": 4.2,
        "drone_battery_pct": 88 - (i // 10),
    }).encode("utf-8")
    req = urllib.request.Request(
        "http://127.0.0.1:8000/api/telemetry/gps",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req) as resp:
        print(i, resp.status, resp.read().decode())
    time.sleep(1)