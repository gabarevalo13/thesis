# DISLOCATE Local Ground Control Station (GCS)

Offline-capable tactical Ground Control Station for local DJI RTMP video ingestion, real-time YOLO26 disaster detection (`Collapsed`, `Flooded Area`, `Landslide`, `Survivor`), automated dataset capture, tactical pin localization, and mission export.

---

## 1. Windows Setup

### Prerequisites
- **Windows 10 / 11**
- **Python 3.10 – 3.12**
- **NVIDIA GPU (e.g., RTX 2060)** with updated CUDA drivers *(optional; falls back to CPU automatically)*
- **MediaMTX** (`mediamtx.exe` for Windows amd64)

### 1.1 Create Virtual Environment & Install Dependencies
Open PowerShell in `c:\dislocate-gcs\`:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install --upgrade pip
pip install -r backend\requirements.txt
```

#### Enable CUDA PyTorch (Recommended for RTX 2060)
If `pip install -r backend\requirements.txt` installed CPU-only PyTorch, install the CUDA-enabled wheel (example for CUDA 12.1):

```powershell
pip install torch torchvision --index-url https://download.pytorch.org/whl/cu121
```

### 1.2 Place YOLO Weights & MediaMTX Binary
1. Place your trained weights at:
   ```text
   c:\dislocate-gcs\models\yolo26n_dislocate.pt
   ```
   *(If the `.pt` file is not present yet, DISLOCATE boots cleanly in **Model missing — Demo Mode** so you can still test the UI, RTMP stream, captures, gallery, and map pins.)*
2. Download the Windows release of **MediaMTX** and place `mediamtx.exe` inside:
   ```text
   c:\dislocate-gcs\mediamtx\mediamtx.exe
   ```

### 1.3 Allow Ports in Windows Firewall
Open an **Administrator PowerShell** and allow TCP ports `1935` (RTMP ingest) and `8000` (FastAPI GCS web UI):

```powershell
New-NetFirewallRule -DisplayName "DISLOCATE RTMP 1935" -Direction Inbound -LocalPort 1935 -Protocol TCP -Action Allow
New-NetFirewallRule -DisplayName "DISLOCATE GCS Web 8000" -Direction Inbound -LocalPort 8000 -Protocol TCP -Action Allow
```

---

## 2. Offline Field Run Guide

### Step 1: Start Windows Mobile Hotspot
1. Open **Settings → Network & internet → Mobile hotspot**.
2. Turn **Mobile hotspot** **On** (2.4 GHz or 5 GHz).
3. Connect your DJI controller's phone/tablet (or DJI RC 2) to the laptop's hotspot Wi-Fi.

### Step 2: Launch MediaMTX
In Terminal 1:
```powershell
cd c:\dislocate-gcs\mediamtx
.\mediamtx.exe .\mediamtx.yml
```
MediaMTX will listen on:
- RTMP: `:1935` (path `live/drone`)
- RTSP: `:8554`

### Step 3: Launch the DISLOCATE Backend
In Terminal 2:
```powershell
cd c:\dislocate-gcs
.\.venv\Scripts\Activate.ps1
uvicorn backend.server:app --host 0.0.0.0 --port 8000 --app-dir backend
```
*(Or from `c:\dislocate-gcs\backend`: `uvicorn server:app --host 0.0.0.0 --port 8000`)*

Open your browser to:
- **http://127.0.0.1:8000/ai-capture** (or `/map`, `/gallery`, `/settings`)

Check **Local Settings** (`/settings`) to view your auto-detected laptop hotspot IPv4 and exact RTMP URL:
```text
rtmp://<LAPTOP_HOTSPOT_IP>:1935/live/drone
```

---

## 3. Connecting DJI Drones

### DJI Phantom 4 (DJI GO 4 — Custom RTMP)
1. Connect your mobile device/tablet to the laptop's Mobile Hotspot.
2. Open **DJI GO 4** → enter Camera View → **Settings (`...`) → Live Broadcast**.
3. Select **Custom** RTMP.
4. Enter:
   ```text
   rtmp://<LAPTOP_HOTSPOT_IP>:1935/live/drone
   ```
5. Start the broadcast. The AI Capture feed will switch from `WAITING FOR DJI RTMP` to the live drone feed.

### DJI Neo (DJI Fly — RC-N3 / RC-N2 or DJI RC 2)
1. Connect the phone/tablet (for RC-N3 / RC-N2) or the **DJI RC 2** to the laptop's Mobile Hotspot.
2. Open **DJI Fly** → **Settings → Transmission → Live Streaming Platforms → RTMP**.
3. Enter:
   ```text
   rtmp://<LAPTOP_HOTSPOT_IP>:1935/live/drone
   ```
4. **Important Caveat (DJI Fly v1.16.0+):** On newer DJI Fly builds (`v1.16.0+`), RTMP livestreaming may require granting **microphone permission** (or toggling audio) before the **Start** button activates; ensure microphone permission is granted to DJI Fly on your mobile device/RC 2 if the stream fails to start.

---

## 4. Troubleshooting
- **Standby banner stays visible (`WAITING FOR DJI RTMP`)**:
  - Verify `mediamtx.exe` is running and shows an incoming publisher on `live/drone`.
  - Confirm the phone/RC is on the laptop's Mobile Hotspot and using the exact IPv4 shown in `/settings`.
  - Confirm Windows Firewall allows TCP `1935`.
- **High latency / stuttering**:
  - DISLOCATE uses a single-frame `latest_frame` buffer to prevent RTMP queue buildup. Ensure your laptop is on **Best Performance** power mode and CUDA PyTorch is installed for RTX 2060 acceleration.
- **Model missing — Demo Mode**:
  - Verify `models\yolo26n_dislocate.pt` exists at the exact path.

---

## 5. Data Privacy & RA 10173 Compliance (Post-Mission Purge)
In accordance with **Republic Act No. 10173 (Data Privacy Act of 2012)**, after exporting your mission archive (`Export Mission` → `captures/exports/dislocate_mission_*.zip`), use the **Purge Captures** button in **Local Settings** (`/settings`)—or send `DELETE /api/mission/purge`—to permanently delete temporary auto-captured frames, manual snapshots, recorded videos, and pin logs from the local station.
