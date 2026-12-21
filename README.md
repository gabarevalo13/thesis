# DISLOCATE Local Ground Control Station (GCS)

Offline-capable tactical Ground Control Station for local DJI RTMP video ingestion, real-time YOLO26 disaster detection (`Collapsed`, `Flooded Area`, `Landslide`, `Survivor`), automated dataset capture, tactical pin localization, and mission export.

---

## 1. One-Time Windows Setup

### Prerequisites
- **Windows 10 / 11** & **Python 3.10 – 3.12**
- **NVIDIA GPU (e.g., RTX 2060)** with CUDA drivers *(optional; falls back to CPU)*
- **MediaMTX** (`mediamtx.exe` for Windows amd64)

### 1.1 Install Dependencies
Open PowerShell in the project root folder (`C:\Users\xxx\thesis`):

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install --upgrade pip
pip install -r backend\requirements.txt
```

*(Optional — Enable CUDA PyTorch for RTX GPUs)*:
```powershell
pip install torch torchvision --index-url https://pytorch.org
```

### 1.2 Add Model Weights & MediaMTX
1. Place trained YOLO weights at `models\yolo26n_dislocate.pt` *(boots in **Demo Mode** if omitted)*.
2. Place `mediamtx.exe` inside `mediamtx\mediamtx.exe`.

### 1.3 Allow Firewall Ports
Run once in an **Administrator PowerShell**:
```powershell
New-NetFirewallRule -DisplayName "DISLOCATE RTMP 1935" -Direction Inbound -LocalPort 1935 -Protocol TCP -Action Allow
New-NetFirewallRule -DisplayName "DISLOCATE GCS Web 8000" -Direction Inbound -LocalPort 8000 -Protocol TCP -Action Allow
```

---

## 2. Offline Field Run Guide

1. **Start Hotspot:** Turn on **Windows Mobile Hotspot** (**Settings → Network & internet → Mobile hotspot**) and connect your DJI controller/phone to it.
2. **Launch System:** Double-click **`start_dislocate.bat`** (or run the two terminals manually below):
   - **Terminal 1 (MediaMTX):**
     ```powershell
     cd C:\Users\Leigh\thesis\mediamtx
     .\mediamtx.exe .\mediamtx.yml
     ```
   - **Terminal 2 (Backend):**
     ```powershell
     cd C:\Users\Leigh\thesis\backend
     ..\.venv\Scripts\python.exe -m uvicorn server:app --host 0.0.0.0 --port 8000
     ```
3. **Open Web UI:** Go to **http://127.0.0** (also available: `/map`, `/gallery`, `/settings`).
4. **Get RTMP URL:** Check **Local Settings** (`/settings`) for your hotspot IPv4 address:
   ```text
   rtmp://192.168.8.48:1935/live/drone
   ```

---

## 3. Connecting DJI Drones

- **DJI Phantom 4 (DJI GO 4):** Camera View → **Settings (`...`) → Live Broadcast → Custom**, enter the RTMP URL above, and start the stream.
- **DJI Neo (DJI Fly):** **Settings → Transmission → Live Streaming Platforms → RTMP**, enter the RTMP URL above, and start the stream.
  > **Note (DJI Fly v1.16.0+):** Grant **Microphone permission** to DJI Fly on your device/RC 2 before starting the stream, or the **Start** button will remain disabled.

---

## 4. Troubleshooting
- **Stuck on `WAITING FOR DJI RTMP`:** Confirm `mediamtx.exe` is running, the drone controller is on the laptop's hotspot, the IPv4 in `/settings` matches your RTMP URL, and Windows Firewall allows TCP `1935`.
- **Lag / Stuttering:** Set Windows power mode to **Best Performance** and verify CUDA PyTorch is installed.
- **Demo Mode Active:** Check that `models\yolo26n_dislocate.pt` is in the exact folder path.

---

## 5. Data Privacy & RA 10173 Compliance
In compliance with **Republic Act No. 10173 (Data Privacy Act of 2012)**, export your mission archive first (**Export Mission** → `captures/exports/dislocate_mission_*.zip`), then click **Purge Captures** in `/settings` (or call `DELETE /api/mission/purge`) to permanently wipe local frames, videos, and pin logs after each mission.



# Testing:
rtmp streaming
"""
rtmp://<LAPTOP_IP>:1935/live/drone
"""

1. Simulate the DJI RTMP Video Stream (No Drone Needed)
powershell:
"""
ffmpeg -re -stream_loop -1 -i "C:\Users\Leigh\Desktop\School Projects\Thesis\RAW DATA DAY 2\test\DJI_20261221101748_0031_D.MP4" -c:v libx264 -preset veryfast -tune zerolatency -an -f flv rtmp://127.0.0.1:1935/live/drone
"""

2. Simulate Live MSDK V4 GPS Telemetry & Auto-Pinning
powershell:
"""
cd C:\Users\Leigh\thesis\test
python sim_msdk.py
"""

3. Test the Android App Without Flying

4. 
