package com.dislocate.bridge

import android.Manifest
import android.graphics.SurfaceTexture
import android.os.Bundle
import android.view.TextureView
import android.widget.Button
import android.widget.EditText
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity
import androidx.core.app.ActivityCompat
import dji.common.error.DJIError
import dji.common.error.DJISDKError
import dji.sdk.base.BaseComponent
import dji.sdk.base.BaseProduct
import dji.sdk.camera.VideoFeeder
import dji.sdk.codec.DJICodecManager
import dji.sdk.products.Aircraft
import dji.sdk.sdkmanager.DJISDKInitEvent
import dji.sdk.sdkmanager.DJISDKManager
import okhttp3.Call
import okhttp3.Callback
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import org.json.JSONObject
import java.io.IOException
import kotlin.math.hypot

class MainActivity : AppCompatActivity(), TextureView.SurfaceTextureListener {

    private lateinit var preview: TextureView
    private lateinit var ipInput: EditText
    private lateinit var statusText: TextView

    private val http = OkHttpClient()
    private var codecManager: DJICodecManager? = null
    private var videoDataListener: VideoFeeder.VideoDataListener? = null

    @Volatile private var forwardingGps = false
    @Volatile private var lastSentMs = 0L
    @Volatile private var latestBatteryPct: Int? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)

        preview = findViewById(R.id.video_preview)
        ipInput = findViewById(R.id.laptop_ip_input)
        statusText = findViewById(R.id.status_text)
        preview.surfaceTextureListener = this

        findViewById<Button>(R.id.btn_start).setOnClickListener { startBridge() }
        findViewById<Button>(R.id.btn_stop).setOnClickListener { stopBridgeAndRelease() }

        ActivityCompat.requestPermissions(
            this,
            arrayOf(Manifest.permission.ACCESS_FINE_LOCATION, Manifest.permission.READ_PHONE_STATE),
            101
        )
        registerDjiSdk()
    }

    private fun registerDjiSdk() {
        DJISDKManager.getInstance().registerApp(applicationContext, object : DJISDKManager.SDKManagerCallback {
            override fun onRegister(error: DJIError) {
                runOnUiThread {
                    statusText.text = if (error == DJISDKError.REGISTRATION_SUCCESS) {
                        "SDK registered — connect Phantom 4 or Mini 2 RC"
                    } else {
                        "SDK registration failed: ${error.description}"
                    }
                }
            }

            override fun onProductConnect(product: BaseProduct?) = bindAircraft(product)
            override fun onProductDisconnect() = runOnUiThread { statusText.text = "Aircraft disconnected" }
            override fun onProductChanged(product: BaseProduct?) = bindAircraft(product)
            override fun onComponentChange(key: BaseProduct.ComponentKey?, old: BaseComponent?, new: BaseComponent?) {
                bindAircraft(DJISDKManager.getInstance().product)
            }
            override fun onInitProcess(event: DJISDKInitEvent?, total: Int) {}
            override fun onDatabaseDownloadProgress(current: Long, total: Long) {}
        })
    }

    private fun bindAircraft(product: BaseProduct?) {
        val aircraft = product as? Aircraft ?: return
        runOnUiThread { statusText.text = "Connected: ${aircraft.model?.displayName ?: "DJI Aircraft"}" }

        // Bind live camera feed to prevent LiveStreamManager -3 error
        if (videoDataListener == null) {
            videoDataListener = VideoFeeder.VideoDataListener { buf, size ->
                codecManager?.sendDataToDecoder(buf, size)
            }
            VideoFeeder.getInstance().primaryVideoFeed.addVideoDataListener(videoDataListener)
        }

        // Battery listener
        aircraft.battery?.setStateCallback { state ->
            latestBatteryPct = state?.chargeRemainingInPercent
        }

        // FlightController state listener (location, alt, yaw, speed)
        aircraft.flightController?.setStateCallback { fcState ->
            if (!forwardingGps) return@setStateCallback
            val now = System.currentTimeMillis()
            if (now - lastSentMs < 1000L) return@setStateCallback

            val loc = fcState.aircraftLocation ?: return@setStateCallback
            val lat = loc.latitude
            val lon = loc.longitude
            if (lat.isNaN() || lon.isNaN() || (kotlin.math.abs(lat) < 1e-6 && kotlin.math.abs(lon) < 1e-6)) {
                return@setStateCallback
            }
            lastSentMs = now

            val yaw = fcState.attitude?.yaw ?: 0.0
            val heading = ((yaw % 360.0) + 360.0) % 360.0
            val speed = hypot(fcState.velocityX.toDouble(), fcState.velocityY.toDouble())
            postGps(lat, lon, loc.altitude.toDouble(), heading, speed, latestBatteryPct)
        }
    }

    private fun startBridge() {
        val ip = ipInput.text.toString().trim()
        if (ip.isEmpty()) {
            statusText.text = "Enter laptop hotspot IP first"
            return
        }

        // 1. Start RTMP push via LiveStreamManager
        val lsm = DJISDKManager.getInstance().liveStreamManager
        if (lsm != null) {
            lsm.setLiveUrl("rtmp://$ip:1935/live/drone")
            lsm.setAudioStreamingEnabled(false)
            lsm.setVideoEncodingEnabled(true)
            Thread {
                val code = lsm.startStream()
                runOnUiThread {
                    statusText.text = if (code == 0) {
                        "RTMP live + GPS sending (msdk_v4)"
                    } else {
                        "RTMP start error ($code) — ensure video preview is visible; GPS active"
                    }
                }
            }.start()
        }

        // 2. Begin throttled 1 Hz GPS POSTs
        forwardingGps = true
    }

    private fun stopBridgeAndRelease() {
        forwardingGps = false
        DJISDKManager.getInstance().liveStreamManager?.stopStream()

        val ip = ipInput.text.toString().trim()
        if (ip.isNotEmpty()) {
            val req = Request.Builder()
                .url("http://$ip:8000/api/telemetry/release")
                .post("{}".toRequestBody("application/json".toMediaType()))
                .build()
            http.newCall(req).enqueue(object : Callback {
                override fun onFailure(call: Call, e: IOException) {}
                override fun onResponse(call: Call, response: Response) { response.close() }
            })
        }
        statusText.text = "Stopped RTMP & released telemetry lock"
    }

    private fun postGps(lat: Double, lon: Double, alt: Double, heading: Double, speed: Double, batt: Int?) {
        val ip = ipInput.text.toString().trim()
        if (ip.isEmpty()) return

        val json = JSONObject().apply {
            put("lat", lat)
            put("lon", lon)
            put("alt", alt)
            put("heading", heading)
            put("speed", speed)
            if (batt != null) put("drone_battery_pct", batt)
            put("source", "msdk_v4")
        }

        val req = Request.Builder()
            .url("http://$ip:8000/api/telemetry/gps")
            .post(json.toString().toRequestBody("application/json".toMediaType()))
            .build()

        http.newCall(req).enqueue(object : Callback {
            override fun onFailure(call: Call, e: IOException) {
                runOnUiThread { statusText.text = "GPS POST failed: ${e.message}" }
            }

            override fun onResponse(call: Call, response: Response) {
                response.use {
                    if (it.code == 409) {
                        val msg = it.body?.string().orEmpty()
                        runOnUiThread { statusText.text = "LOCKED (409): $msg" }
                    } else if (it.isSuccessful) {
                        runOnUiThread {
                            statusText.text = "Sending MSDK V4 GPS: %.5f, %.5f (%.1fm)".format(lat, lon, alt)
                        }
                    }
                }
            }
        })
    }

    override fun onSurfaceTextureAvailable(surface: SurfaceTexture, width: Int, height: Int) {
        if (codecManager == null) codecManager = DJICodecManager(this, surface, width, height)
    }
    override fun onSurfaceTextureSizeChanged(surface: SurfaceTexture, width: Int, height: Int) {}
    override fun onSurfaceTextureDestroyed(surface: SurfaceTexture): Boolean {
        codecManager?.cleanSurface()
        codecManager = null
        return false
    }
    override fun onSurfaceTextureUpdated(surface: SurfaceTexture) {}
}