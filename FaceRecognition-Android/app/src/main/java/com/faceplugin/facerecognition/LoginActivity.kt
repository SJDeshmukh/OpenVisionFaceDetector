package com.faceplugin.facerecognition

import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.widget.Button
import android.widget.EditText
import android.widget.Toast
import androidx.appcompat.app.AppCompatActivity
import com.faceplugin.facerecognition.api.LoginRequest
import com.faceplugin.facerecognition.api.LoginResponse
import com.faceplugin.facerecognition.api.RetrofitClient
import retrofit2.Call
import retrofit2.Callback
import retrofit2.Response

import android.widget.TextView
import android.view.View
import android.provider.Settings
import java.security.MessageDigest
import android.animation.AnimatorSet
import android.animation.ObjectAnimator
import android.widget.ImageView
import android.content.Context
import android.os.Build
import android.os.VibrationEffect
import android.os.Vibrator
import android.os.VibratorManager
import android.Manifest
import android.content.pm.PackageManager
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import com.google.android.gms.location.LocationRequest
import com.google.android.gms.location.LocationServices
import com.google.android.gms.location.LocationSettingsRequest
import com.google.android.gms.location.Priority
import com.google.android.gms.common.api.ResolvableApiException
import android.content.IntentSender
import android.util.Base64
import java.security.SecureRandom
import javax.crypto.SecretKeyFactory
import javax.crypto.spec.PBEKeySpec

class LoginActivity : AppCompatActivity() {

    companion object {
        private const val OFFLINE_KDF_VERSION = 2
        private const val OFFLINE_KDF_ITERATIONS = 180_000
        private const val OFFLINE_KDF_BITS = 256
    }

    private val REQUEST_CHECK_SETTINGS = 1001
    private val REQUEST_PERMISSIONS = 100

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_login)

        checkAndPromptPermissionsAndLocation()

        // Show connected server (Debug info)
        // User-facing branding: do not expose raw server URL
        // Toast removed to preserve clean TapInX branding

        val etUsername = findViewById<EditText>(R.id.et_username)
        val etPassword = findViewById<EditText>(R.id.et_password)
        val btnLogin = findViewById<Button>(R.id.btn_login)
        val btnRegister = findViewById<TextView>(R.id.btn_register)
        val tvServerUrl = findViewById<TextView>(R.id.tv_server_url)
        val tvBusiness = findViewById<TextView>(R.id.tv_business_name)
        val btnParentLogin = findViewById<TextView>(R.id.btn_parent_login)
        val btnFacultyLogin = findViewById<TextView>(R.id.btn_faculty_login)

        findViewById<TextView>(R.id.tv_privacy_policy)?.setOnClickListener {
            try {
                val browserIntent = Intent(Intent.ACTION_VIEW, Uri.parse("https://tapinx.in/privacy-policy"))
                startActivity(browserIntent)
            } catch (_: Exception) {
                Toast.makeText(this, "Visit https://tapinx.in/privacy-policy", Toast.LENGTH_LONG).show()
            }
        }

        val etStudentId = findViewById<EditText>(R.id.et_student_id)
        val etMobileNumber = findViewById<EditText>(R.id.et_mobile_number)
        var isParentLogin = false

        fun switchToStaffLogin() {
            isParentLogin = false
            etUsername.visibility = View.VISIBLE
            etPassword.visibility = View.VISIBLE
            btnRegister.visibility = View.GONE
            etStudentId.visibility = View.GONE
            etMobileNumber.visibility = View.GONE
            btnLogin.text = "Faculty / Staff Sign In"
            btnFacultyLogin.text = "← Student / Parent Login"
        }

        fun switchToParentLogin() {
            isParentLogin = true
            etUsername.visibility = View.GONE
            etPassword.visibility = View.GONE
            etStudentId.visibility = View.VISIBLE
            etMobileNumber.visibility = View.VISIBLE
            btnLogin.text = "Sign in to AttendX"
            btnFacultyLogin.text = "Faculty Login"
        }

        btnParentLogin.setOnClickListener {
            if (!isParentLogin) {
                isParentLogin = true
                etUsername.visibility = View.GONE
                etPassword.visibility = View.GONE
                btnRegister.visibility = View.GONE
                etStudentId.visibility = View.VISIBLE
                etMobileNumber.visibility = View.VISIBLE
                btnParentLogin.text = "Back to Staff Login"
                btnLogin.text = "Secure Parent Login"
            } else {
                isParentLogin = false
                etUsername.visibility = View.VISIBLE
                etPassword.visibility = View.VISIBLE
                btnRegister.visibility = View.GONE
                etStudentId.visibility = View.GONE
                etMobileNumber.visibility = View.GONE
                btnParentLogin.text = "Parent Portal Login"
                btnLogin.text = "SIGN IN"
            }
        }

        btnFacultyLogin.setOnClickListener {
            if (isParentLogin) switchToStaffLogin() else switchToParentLogin()
        }

        // AttendX Customization
        if (BuildConfig.IS_ATTENDX) {
            // Default to parent/student login; faculty can tap "Faculty Login" to switch
            isParentLogin = true
            etUsername.visibility = View.GONE
            etPassword.visibility = View.GONE
            btnRegister.visibility = View.GONE
            etStudentId.visibility = View.VISIBLE
            etMobileNumber.visibility = View.VISIBLE
            btnParentLogin.visibility = View.GONE
            btnFacultyLogin.visibility = View.VISIBLE
            btnLogin.text = "Sign in to AttendX"
        }

        try {
            val prefs = SecurePreferences.get(applicationContext)
            var code = prefs.getString("selected_business_type_code", null)
            var label = prefs.getString("selected_business_type_label", null)
            if (code.isNullOrBlank()) {
                code = prefs.getString("selected_business_type", null)
            }
            val allowParentLogin = try {
                prefs.getBoolean("selected_allow_parent_login", code?.equals("school", true) == true)
            } catch (_: Exception) {
                code?.equals("school", true) == true
            }
            if (label.isNullOrBlank()) {
                label = when (code?.lowercase()) {
                    "school" -> "School / College"
                    "wages" -> "Daily Wages / Workforce"
                    "enterprise" -> "Enterprise (Custom)"
                    else -> code
                }
            }
            if (!code.isNullOrBlank()) {
                tvBusiness.text = "Business: $label"
                if (!BuildConfig.IS_ATTENDX) {
                    btnParentLogin.visibility = if (allowParentLogin) View.VISIBLE else View.GONE
                }
            } else {
                tvBusiness.text = "Business: -"
                if (!BuildConfig.IS_ATTENDX) btnParentLogin.visibility = View.GONE
            }
        } catch (_: Exception) {
            tvBusiness.text = "Business: -"
            if (!BuildConfig.IS_ATTENDX) btnParentLogin.visibility = View.GONE
        }
        
        tvServerUrl.text = "TapInX"
        tvServerUrl.setOnClickListener {
            showServerUrlDialog()
        }

        btnLogin.setOnClickListener {
            haptic()
            if (isParentLogin) {
                val studentId = etStudentId.text.toString().trim()
                val mobile = etMobileNumber.text.toString().trim()
                if (studentId.isEmpty() || mobile.isEmpty()) {
                    Toast.makeText(this, "Enter Student ID or Email and Mobile Number", Toast.LENGTH_SHORT).show()
                    return@setOnClickListener
                }
                
                val deviceId = Settings.Secure.getString(contentResolver, Settings.Secure.ANDROID_ID)
                val prefs = SecurePreferences.get(applicationContext)
                var vendorId = prefs.getInt("vendor_id", -1)
                // Fall back to the vendor resolved from business selection before
                // defaulting to 1, matching EnrollFragment. Otherwise first-time
                // parent logins hit the wrong vendor and fail with "No identity found".
                if (vendorId == -1) vendorId = prefs.getInt("selected_vendor_id", -1)
                if (vendorId == -1) vendorId = 1
                
                val request = com.faceplugin.facerecognition.api.ParentLoginRequest(studentId, mobile, deviceId, vendorId, "")
                
                RetrofitClient.getService().parentLogin(request).enqueue(object : Callback<LoginResponse> {
                    override fun onResponse(call: Call<LoginResponse>, response: Response<LoginResponse>) {
                        if (response.isSuccessful && response.body()?.status == "success") {
                             val token = response.body()?.token
                             val role = response.body()?.role
                             val vId = response.body()?.vendorId
                             val resolvedStudentId = response.body()?.studentId?.takeIf { it.isNotBlank() } ?: studentId
                             val faceRegistered = response.body()?.faceRegistered ?: false
                             val faceTemplate = response.body()?.faceTemplate
                             
                             val vertical = response.body()?.getVertical()
                             val hasBulkAttendance = response.body()?.getHasBulkAttendance() ?: false
                             val appMode = try { response.body()?.let {
                                 val jo = com.google.gson.Gson().toJsonTree(it).asJsonObject
                                 jo.get("app_mode")?.asString
                             } } catch (_: Exception) { null }
                             val editor = prefs.edit()
                             if (token != null) editor.putString("token", token)
                             if (role != null) editor.putString("role", role)
                             if (vId != null) editor.putInt("vendor_id", vId)
                             editor.putBoolean("is_kiosk", false)
                             editor.putBoolean("face_registered", faceRegistered)
                             if (faceTemplate != null) editor.putString("parent_face_template", faceTemplate)
                             editor.putString("student_id", resolvedStudentId)
                             editor.putString("parent_student_number", resolvedStudentId)
                             editor.putString("parent_mobile_number", mobile)
                             if (vertical != null) editor.putString("parent_vendor_vertical", vertical)
                             editor.putBoolean("parent_has_bulk_attendance", hasBulkAttendance)
                             if (appMode != null) editor.putString("parent_app_mode", appMode)
                             editor.apply()

                             if (token != null) RetrofitClient.setAuthToken(token)

                             // Register FCM token so backend can reach this device
                             // even when the app is fully closed.
                             AppFirebaseMessagingService.registerCurrentToken(this@LoginActivity)

                             runLogoShineThenNavigate()
                        } else {
                             var errorMsg = "Login Failed"
                             try {
                                 val errorBody = response.errorBody()?.string()
                                 if (!errorBody.isNullOrEmpty() && errorBody.contains("error")) {
                                     val start = errorBody.indexOf("\"error\"") + 9
                                     val end = errorBody.indexOf("\"", start)
                                     if (start > 8 && end > start) {
                                         errorMsg = errorBody.substring(start, end).replace("\\", "")
                                     }
                                 } else {
                                     errorMsg = response.body()?.error ?: "Invalid credentials"
                                 }
                             } catch (e: Exception) {
                                 e.printStackTrace()
                             }
                             Toast.makeText(this@LoginActivity, errorMsg, Toast.LENGTH_LONG).show()
                        }
                    }
                    override fun onFailure(call: Call<LoginResponse>, t: Throwable) {
                        Toast.makeText(this@LoginActivity, "Network Error: ${t.message}", Toast.LENGTH_SHORT).show()
                    }
                })
                return@setOnClickListener
            }

            val username = etUsername.text.toString().trim()
            val password = etPassword.text.toString().trim()

            if (username.isEmpty() || password.isEmpty()) {
                Toast.makeText(this, "Please enter email and password", Toast.LENGTH_SHORT).show()
                return@setOnClickListener
            }
            if (!android.util.Patterns.EMAIL_ADDRESS.matcher(username).matches()) {
                Toast.makeText(this, "Please enter a valid registered email", Toast.LENGTH_SHORT).show()
                return@setOnClickListener
            }

            val deviceId = Settings.Secure.getString(contentResolver, Settings.Secure.ANDROID_ID)
            val request = LoginRequest(username, password, deviceId)

            val online = try {
                NetworkUtils.isOnline(applicationContext)
            } catch (_: Exception) {
                false
            }

            if (!online) {
                if (tryOfflineLogin(username, password)) {
                    val prefs = SecurePreferences.get(applicationContext)
                    val target = getTargetActivity(prefs)
                    val intent = Intent(this@LoginActivity, target)
                    startActivity(intent)
                    finish()
                } else {
                    Toast.makeText(this, "Offline: Login needs last successful credentials", Toast.LENGTH_SHORT).show()
                }
                return@setOnClickListener
            }

            RetrofitClient.getService().login(request).enqueue(object : Callback<LoginResponse> {
                override fun onResponse(call: Call<LoginResponse>, response: Response<LoginResponse>) {
                    if (response.isSuccessful && response.body()?.status == "success") {
                        val body = response.body()
                        val token = body?.token
                        val vendorId = body?.vendorId
                        val companyId = body?.companyId
                        val role = body?.role
                        val isKiosk = body?.isKiosk == true
                        val hasBulkAttendance = body?.getHasBulkAttendance() == true
                        
                        // Save login state
                        val prefs = SecurePreferences.get(applicationContext)
                        val editor = prefs.edit()
                        editor.putString("username", username)
                        if (!role.isNullOrBlank()) editor.putString("role", role)
                        if (token != null) editor.putString("token", token)
                        if (vendorId != null) editor.putInt("vendor_id", vendorId)
                        if (companyId != null) editor.putInt("company_id", companyId)
                        editor.putBoolean("is_kiosk", isKiosk)
                        editor.putBoolean("has_bulk_attendance", hasBulkAttendance)
                        try {
                            val vc = body?.vendorConfig
                            val cached = when {
                                vc == null || vc.isJsonNull -> null
                                vc.isJsonArray -> vc.asJsonArray.toString()
                                vc.isJsonObject -> {
                                    val obj = vc.asJsonObject
                                    val reg = obj.get("registration_config")
                                    when {
                                        reg != null && reg.isJsonArray -> reg.asJsonArray.toString()
                                        reg != null && reg.isJsonObject && reg.asJsonObject.get("fields")?.isJsonArray == true ->
                                            reg.asJsonObject.getAsJsonArray("fields").toString()
                                        else -> null
                                    }
                                }
                                else -> null
                            }
                            if (!cached.isNullOrBlank()) {
                                editor.putString("cached_registration_config", cached)
                            }
                        } catch (_: Exception) {}
                        val kioskPin = body?.kioskPin?.takeIf { it.isNotBlank() }
                        if (kioskPin != null) editor.putString("kiosk_pin", kioskPin)
                        else editor.remove("kiosk_pin")
                        editor.apply()
                        saveOfflineUserCredentials(
                            username, password, role, token, vendorId, companyId,
                            kioskPin, isKiosk, hasBulkAttendance,
                        )

                        // Set token in RetrofitClient
                        if (token != null) {
                            RetrofitClient.setAuthToken(token)
                        }

                        // Prompt for device place on first run (or if admin configured slots and not yet confirmed)
                        try {
                            val prefs = SecurePreferences.get(applicationContext)
                            val cachedName = prefs.getString("device_name", null)
                            val alreadyPrompted = try { prefs.getBoolean("place_onboarded", false) } catch (_: Exception) { false }
                            val deviceId = Settings.Secure.getString(contentResolver, Settings.Secure.ANDROID_ID)
                            
                            // Helper to fetch slots and show picker
                            fun fetchSlotsAndPick(includeDeleted: Boolean = false) {
                                RetrofitClient.getService().getMobileDeviceSlots(includeDeleted).enqueue(object: Callback<com.google.gson.JsonObject> {
                                    override fun onResponse(call: Call<com.google.gson.JsonObject>, resp: Response<com.google.gson.JsonObject>) {
                                        val arr = resp.body()?.getAsJsonArray("slots")
                                        val slots = mutableListOf<String>()
                                        if (arr != null && !arr.isJsonNull) {
                                            for (el in arr) {
                                                if (el != null && !el.isJsonNull) {
                                                    try { slots.add(el.asString) } catch (_: Exception) {}
                                                }
                                            }
                                        }
                                        if (slots.isNotEmpty()) {
                                            showSlotSelectionDialog(slots, { selected ->
                                                try {
                                                    val obj = com.google.gson.JsonObject()
                                                    obj.addProperty("device_id", deviceId)
                                                    obj.addProperty("slot_name", selected)
                                                    RetrofitClient.getService().assignMobileDeviceSlot(obj).enqueue(object: Callback<com.google.gson.JsonObject> {
                                                        override fun onResponse(call: Call<com.google.gson.JsonObject>, resp2: Response<com.google.gson.JsonObject>) {
                                                            try {
                                                                prefs.edit().putString("device_name", selected).apply()
                                                                prefs.edit().putBoolean("place_onboarded", true).apply()
                                                            } catch (_: Exception) {}
                                                            runLogoShineThenNavigate()
                                                        }
                                                        override fun onFailure(call: Call<com.google.gson.JsonObject>, t: Throwable) {
                                                            Toast.makeText(this@LoginActivity, "Slot assign failed: ${t.message}", Toast.LENGTH_SHORT).show()
                                                            runLogoShineThenNavigate()
                                                        }
                                                    })
                                                } catch (_: Exception) {
                                                    runLogoShineThenNavigate()
                                                }
                                            }, if (!includeDeleted) { { fetchSlotsAndPick(true) } } else null)
                                        } else {
                                            runLogoShineThenNavigate()
                                        }
                                    }
                                    override fun onFailure(call: Call<com.google.gson.JsonObject>, t: Throwable) {
                                        runLogoShineThenNavigate()
                                    }
                                })
                            }
                            
                            // Always run onboarding once per install (or when not yet confirmed)
                            // Only the vendor-designated kiosk account requires a place.
                            if (isKiosk && (!alreadyPrompted || cachedName.isNullOrBlank())) {
                                // Login already contains the authoritative slot state. Avoid two
                                // extra serial API round trips before opening the kiosk.
                                val loginDeviceName = body?.deviceName?.trim()
                                if (!loginDeviceName.isNullOrBlank()) {
                                    prefs.edit()
                                        .putString("device_name", loginDeviceName)
                                        .putBoolean("place_onboarded", true)
                                        .apply()
                                    runLogoShineThenNavigate()
                                    return
                                }
                                val loginSlots = mutableListOf<String>()
                                try {
                                    val arr = body?.availableSlots
                                    if (arr != null && arr.isJsonArray) {
                                        for (el in arr.asJsonArray) {
                                            if (el != null && !el.isJsonNull) loginSlots.add(el.asString)
                                        }
                                    }
                                } catch (_: Exception) {}
                                if (body?.deviceSlotRequired == true && loginSlots.isNotEmpty()) {
                                    showSlotSelectionDialog(loginSlots, { selected ->
                                        val obj = com.google.gson.JsonObject()
                                        obj.addProperty("device_id", deviceId)
                                        obj.addProperty("slot_name", selected)
                                        RetrofitClient.getService().assignMobileDeviceSlot(obj).enqueue(object: Callback<com.google.gson.JsonObject> {
                                            override fun onResponse(call: Call<com.google.gson.JsonObject>, resp: Response<com.google.gson.JsonObject>) {
                                                prefs.edit().putString("device_name", selected).putBoolean("place_onboarded", true).apply()
                                                runLogoShineThenNavigate()
                                            }
                                            override fun onFailure(call: Call<com.google.gson.JsonObject>, t: Throwable) {
                                                runLogoShineThenNavigate()
                                            }
                                        })
                                    })
                                    return
                                }
                                RetrofitClient.getService().getMobileDeviceInfo().enqueue(object: Callback<com.google.gson.JsonObject> {
                                    override fun onResponse(call: Call<com.google.gson.JsonObject>, infoResp: Response<com.google.gson.JsonObject>) {
                                        val body = infoResp.body()
                                        val assigned = if (body != null && body.has("device_name") && !body.get("device_name").isJsonNull) {
                                            body.get("device_name").asString
                                        } else null

                                        if (!assigned.isNullOrBlank()) {
                                            // Sync local storage if server already has it
                                            prefs.edit().putString("device_name", assigned).apply()
                                            prefs.edit().putBoolean("place_onboarded", true).apply()
                                            
                                            val builder = androidx.appcompat.app.AlertDialog.Builder(this@LoginActivity)
                                            builder.setTitle("Device Place")
                                            builder.setMessage("This device is assigned to \"$assigned\". Use it or change?")
                                            builder.setPositiveButton("Use \"$assigned\"") { dialog, _ ->
                                                runLogoShineThenNavigate()
                                            }
                                            builder.setNegativeButton("Change Place") { dialog, _ ->
                                                fetchSlotsAndPick(false)
                                            }
                                            builder.setCancelable(false)
                                            builder.show()
                                        } else {
                                            // Not assigned: fetch available slots for selection
                                            fetchSlotsAndPick(false)
                                        }
                                    }
                                    override fun onFailure(call: Call<com.google.gson.JsonObject>, t: Throwable) {
                                        fetchSlotsAndPick(false)
                                    }
                                })
                                return
                            }
                        } catch (_: Exception) {}

                        runLogoShineThenNavigate()
                    } else {
                        var errorMsg = "Login failed"
                        try {
                            val errorBody = response.errorBody()?.string()
                            if (!errorBody.isNullOrEmpty() && errorBody.contains("error")) {
                                // Manual JSON parsing since we don't have a Gson helper ready here for error body
                                val start = errorBody.indexOf("\"error\"") + 9
                                val end = errorBody.indexOf("\"", start)
                                if (start > 8 && end > start) {
                                    errorMsg = errorBody.substring(start, end).replace("\\", "")
                                }
                            } else {
                                errorMsg = response.body()?.error ?: "Invalid credentials"
                            }
                        } catch (e: Exception) {
                            e.printStackTrace()
                        }
                        Toast.makeText(this@LoginActivity, errorMsg, Toast.LENGTH_SHORT).show()
                    }
                }

                override fun onFailure(call: Call<LoginResponse>, t: Throwable) {
                    if (tryOfflineLogin(username, password)) {
                        Toast.makeText(this@LoginActivity, "Offline: Using cached login", Toast.LENGTH_SHORT).show()
                        runLogoShineThenNavigate()
                    } else {
                        Toast.makeText(this@LoginActivity, "Network error: ${t.message}", Toast.LENGTH_SHORT).show()
                    }
                }
            })
        }

        // People are enrolled only after an authorized vendor signs in and
        // opens the Enrol tab. The login screen must never create a vendor or
        // let an unauthenticated person select a company to join.
        btnRegister.visibility = View.GONE

    }

    private fun showSlotSelectionDialog(options: List<String>, onChosen: (String) -> Unit, onMore: (() -> Unit)? = null) {
        if (options.isEmpty()) { onChosen.invoke(""); return }
        val builder = androidx.appcompat.app.AlertDialog.Builder(this)
        builder.setTitle("Select Device Place")
        var selectedIndex = 0
        val arr = options.toTypedArray()
        builder.setSingleChoiceItems(arr, 0) { _, which ->
            selectedIndex = which
        }
        builder.setPositiveButton("Confirm") { dialog, _ ->
            onChosen.invoke(arr[selectedIndex])
            dialog.dismiss()
        }
        if (onMore != null) {
            builder.setNeutralButton("More options") { dialog, _ ->
                onMore.invoke()
                dialog.dismiss()
            }
        }
        builder.setNegativeButton("Cancel") { dialog, _ ->
            dialog.cancel()
        }
        builder.setCancelable(false)
        builder.show()
    }

    private fun runLogoShineThenNavigate() {
        try {
            val logo = findViewById<ImageView>(R.id.logo_login)
            val shine = findViewById<View>(R.id.logo_shine)
            if (logo != null && shine != null) {
                shine.visibility = View.VISIBLE
                shine.alpha = 0.0f
                // Position shine to start left outside logo bounds
                val width = logo.width.toFloat()
                val startX = -width * 0.6f
                val endX = width * 0.6f
                shine.translationX = startX
                // Animations: alpha up, slide across, alpha down
                val fadeIn = ObjectAnimator.ofFloat(shine, "alpha", 0f, 0.9f)
                fadeIn.duration = 60
                val slide = ObjectAnimator.ofFloat(shine, "translationX", startX, endX)
                slide.duration = 160
                val fadeOut = ObjectAnimator.ofFloat(shine, "alpha", 0.9f, 0f)
                fadeOut.duration = 60
                val set = AnimatorSet()
                set.playSequentially(fadeIn, slide, fadeOut)
                set.start()
                shine.postDelayed({
                    shine.visibility = View.GONE
                    val prefs = SecurePreferences.get(applicationContext)
                    val target = getTargetActivity(prefs)
                    val intent = Intent(this@LoginActivity, target)
                    startActivity(intent)
                    finish()
                }, 280)
            } else {
                val prefs = SecurePreferences.get(applicationContext)
                val target = getTargetActivity(prefs)
                val intent = Intent(this@LoginActivity, target)
                startActivity(intent)
                finish()
            }
        } catch (_: Exception) {
            val prefs = SecurePreferences.get(applicationContext)
            val target = getTargetActivity(prefs)
            val intent = Intent(this@LoginActivity, target)
            startActivity(intent)
            finish()
        }
    }

    private fun getTargetActivity(prefs: android.content.SharedPreferences): Class<*> {
        val role = prefs.getString("role", null)
        val facultyCapableRole = role in setOf(
            "faculty", "year_admin", "branch_admin", "vendor_admin", "admin", "owner"
        )
        val useFacultyAttendance = facultyCapableRole &&
            prefs.getBoolean("has_bulk_attendance", false)
        return when {
            role == "parent" -> if (prefs.getBoolean("face_registered", false)) {
                ParentActivity::class.java
            } else {
                ParentFaceRegistrationActivity::class.java
            }
            useFacultyAttendance -> FacultyActivity::class.java
            role == "owner"   -> OwnerActivity::class.java
            else              -> MainActivity::class.java
        }
    }

    private fun showServerUrlDialog() {
        val builder = androidx.appcompat.app.AlertDialog.Builder(this)
        builder.setTitle("Set Server URL")

        val input = EditText(this)
        input.setText(RetrofitClient.getBaseUrl())
        builder.setView(input)

        builder.setPositiveButton("Save") { dialog, which ->
            var url = input.text.toString().trim()
            if (url.isNotEmpty()) {
                val lower = url.lowercase()
                if (lower.contains(":5173")) {
                    Toast.makeText(this, "Enter backend URL like http://<LAN_IP>:5001", Toast.LENGTH_LONG).show()
                    return@setPositiveButton
                }
                if (!url.endsWith("/")) url += "/"
                RetrofitClient.setBaseUrl(url)
                
                val prefs = SecurePreferences.get(applicationContext)
                prefs.edit().putString("server_url", url).apply()
                
                findViewById<TextView>(R.id.tv_server_url).text = "Server: $url"
                Toast.makeText(this, "Server URL updated", Toast.LENGTH_SHORT).show()
            }
        }
        builder.setNegativeButton("Cancel") { dialog, which -> dialog.cancel() }

        builder.show()
    }

    @Suppress("DEPRECATION")
    private fun haptic() {
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                val vm = getSystemService(Context.VIBRATOR_MANAGER_SERVICE) as VibratorManager
                vm.defaultVibrator.vibrate(VibrationEffect.createOneShot(40, VibrationEffect.DEFAULT_AMPLITUDE))
            } else {
                val v = getSystemService(Context.VIBRATOR_SERVICE) as Vibrator
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                    v.vibrate(VibrationEffect.createOneShot(40, VibrationEffect.DEFAULT_AMPLITUDE))
                } else {
                    v.vibrate(40)
                }
            }
        } catch (_: Exception) {}
    }

    private fun saveOfflineUserCredentials(
        username: String,
        password: String,
        role: String?,
        token: String?,
        vendorId: Int?,
        companyId: Int?,
        kioskPin: String?,
        isKiosk: Boolean,
        hasBulkAttendance: Boolean
    ) {
        try {
            val prefs = SecurePreferences.get(applicationContext)
            val editor = prefs.edit()
            val normalizedUser = username.trim().lowercase()
            val salt = ByteArray(16).also { SecureRandom().nextBytes(it) }
            val hash = deriveOfflinePassword(password, salt)
            val userKey = "offline_user_" + hashString(normalizedUser)
            val userObj = org.json.JSONObject().apply {
                put("username", username)
                put("hash", hash)
                put("salt", Base64.encodeToString(salt, Base64.NO_WRAP))
                put("kdf_version", OFFLINE_KDF_VERSION)
                put("kdf_iterations", OFFLINE_KDF_ITERATIONS)
                put("role", role ?: "user")
                put("token", token ?: "")
                put("vendor_id", vendorId ?: -1)
                put("company_id", companyId ?: -1)
                if (!kioskPin.isNullOrBlank()) put("kiosk_pin", kioskPin)
                put("is_kiosk", isKiosk)
                put("has_bulk_attendance", hasBulkAttendance)
            }
            editor.putString(userKey, userObj.toString())
            editor.putString("offline_username", username)
            editor.remove("offline_login_hash")
            editor.putString("offline_saved_role", role ?: "user")
            editor.putString("offline_saved_token", token ?: "")
            editor.putInt("offline_saved_vendor_id", vendorId ?: -1)
            editor.putInt("offline_saved_company_id", companyId ?: -1)
            editor.putBoolean("offline_saved_is_kiosk", isKiosk)
            editor.putBoolean("offline_saved_has_bulk_attendance", hasBulkAttendance)
            editor.apply()
        } catch (_: Exception) {}
    }

    private fun hashString(input: String): String {
        val bytes = MessageDigest.getInstance("SHA-256").digest(input.toByteArray(Charsets.UTF_8))
        val sb = StringBuilder(bytes.size * 2)
        for (b in bytes) {
            sb.append(String.format("%02x", b))
        }
        return sb.toString()
    }

    private fun offlineLoginHash(username: String, password: String): String {
        return hashString("${username.trim().lowercase()}:$password")
    }

    private fun deriveOfflinePassword(password: String, salt: ByteArray, iterations: Int = OFFLINE_KDF_ITERATIONS): String {
        val spec = PBEKeySpec(password.toCharArray(), salt, iterations, OFFLINE_KDF_BITS)
        return try {
            val bytes = SecretKeyFactory.getInstance("PBKDF2WithHmacSHA256").generateSecret(spec).encoded
            Base64.encodeToString(bytes, Base64.NO_WRAP)
        } finally {
            spec.clearPassword()
        }
    }

    private fun constantTimeEquals(expected: String, actual: String): Boolean {
        if (expected.isEmpty() || actual.isEmpty()) return false
        return MessageDigest.isEqual(
            expected.toByteArray(Charsets.UTF_8),
            actual.toByteArray(Charsets.UTF_8)
        )
    }

    private fun tryOfflineLogin(username: String, password: String): Boolean {
        val prefs = SecurePreferences.get(applicationContext)
        val normalizedUser = username.trim().lowercase()
        val userKey = "offline_user_" + hashString(normalizedUser)
        val userJsonStr = prefs.getString(userKey, null)
        val legacyCandidateHash = offlineLoginHash(username, password)

        var authenticated = false
        var needsPasswordUpgrade = false
        var targetRole: String? = null
        var targetToken: String? = null
        var targetVendorId = -1
        var targetCompanyId = -1
        var targetKioskPin: String? = null
        var targetIsKiosk = false
        var targetHasBulkAttendance = false

        if (!userJsonStr.isNullOrBlank()) {
            try {
                val obj = org.json.JSONObject(userJsonStr)
                val storedHash = obj.optString("hash", "")
                val kdfVersion = obj.optInt("kdf_version", 1)
                val candidateHash = if (kdfVersion >= OFFLINE_KDF_VERSION) {
                    val salt = Base64.decode(obj.getString("salt"), Base64.NO_WRAP)
                    val iterations = obj.optInt("kdf_iterations", OFFLINE_KDF_ITERATIONS)
                        .coerceIn(100_000, 1_000_000)
                    deriveOfflinePassword(password, salt, iterations)
                } else {
                    needsPasswordUpgrade = true
                    legacyCandidateHash
                }
                if (constantTimeEquals(storedHash, candidateHash)) {
                    authenticated = true
                    targetRole = obj.optString("role", "user")
                    targetToken = obj.optString("token", "")
                    targetVendorId = obj.optInt("vendor_id", -1)
                    targetCompanyId = obj.optInt("company_id", -1)
                    targetKioskPin = obj.optString("kiosk_pin", "").takeIf { it.isNotBlank() }
                    targetIsKiosk = obj.optBoolean("is_kiosk", false)
                    targetHasBulkAttendance = obj.optBoolean("has_bulk_attendance", false)
                }
            } catch (_: Exception) {}
        }

        // Fallback to single-user legacy offline cache
        if (!authenticated) {
            val savedUser = prefs.getString("offline_username", null) ?: prefs.getString("username", null)
            val savedHash = prefs.getString("offline_login_hash", null)
            if (!savedUser.isNullOrBlank() && savedUser.equals(username, ignoreCase = true) &&
                savedHash != null && constantTimeEquals(savedHash, legacyCandidateHash)) {
                authenticated = true
                needsPasswordUpgrade = true
                targetRole = prefs.getString("offline_saved_role", null) ?: prefs.getString("role", "user")
                targetToken = prefs.getString("offline_saved_token", null) ?: prefs.getString("token", "")
                targetVendorId = prefs.getInt("offline_saved_vendor_id", -1).let {
                    if (it != -1) it else prefs.getInt("vendor_id", -1)
                }
                targetCompanyId = prefs.getInt("offline_saved_company_id", -1).let {
                    if (it != -1) it else prefs.getInt("company_id", -1)
                }
                targetKioskPin = prefs.getString("kiosk_pin", null)?.takeIf { it.isNotBlank() }
                targetIsKiosk = prefs.getBoolean("offline_saved_is_kiosk", false)
                targetHasBulkAttendance = prefs.getBoolean(
                    "offline_saved_has_bulk_attendance",
                    prefs.getBoolean("has_bulk_attendance", false),
                )
            }
        }

        if (!authenticated) return false

        // Successfully authenticated offline! Restore active session state
        val editor = prefs.edit()
        editor.putString("username", username)
        editor.putString("role", targetRole ?: "user")
        if (!targetToken.isNullOrBlank()) {
            editor.putString("token", targetToken)
            RetrofitClient.setAuthToken(targetToken)
        }
        if (targetVendorId != -1) {
            editor.putInt("vendor_id", targetVendorId)
        }
        if (targetCompanyId != -1) {
            editor.putInt("company_id", targetCompanyId)
        }
        if (!targetKioskPin.isNullOrBlank()) editor.putString("kiosk_pin", targetKioskPin)
        else editor.remove("kiosk_pin")
        editor.putBoolean("is_kiosk", targetIsKiosk)
        editor.putBoolean("has_bulk_attendance", targetHasBulkAttendance)
        editor.apply()
        if (needsPasswordUpgrade) {
            saveOfflineUserCredentials(
                username,
                password,
                targetRole,
                targetToken,
                targetVendorId.takeIf { it != -1 },
                targetCompanyId.takeIf { it != -1 },
                targetKioskPin,
                targetIsKiosk,
                targetHasBulkAttendance,
            )
        }
        return true
    }

    private fun checkAndPromptPermissionsAndLocation() {
        val permissions = mutableListOf(
            Manifest.permission.CAMERA,
            Manifest.permission.ACCESS_FINE_LOCATION,
            Manifest.permission.ACCESS_COARSE_LOCATION
        )
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            permissions.add(Manifest.permission.POST_NOTIFICATIONS)
        }

        val ungranted = permissions.filter {
            ContextCompat.checkSelfPermission(this, it) != PackageManager.PERMISSION_GRANTED
        }
        if (ungranted.isNotEmpty()) {
            val prefs = SecurePreferences.get(applicationContext)
            val disclosureAccepted = prefs.getBoolean("privacy_disclosure_accepted", false)
            if (!disclosureAccepted) {
                showProminentPrivacyDisclosure(ungranted)
            } else {
                ActivityCompat.requestPermissions(this, ungranted.toTypedArray(), REQUEST_PERMISSIONS)
            }
        } else {
            promptEnableLocationSettings()
        }
    }

    private fun showProminentPrivacyDisclosure(ungranted: List<String>) {
        androidx.appcompat.app.AlertDialog.Builder(this)
            .setTitle("Permissions & Privacy Notice")
            .setMessage(
                "TapInX requires the following permissions to verify attendance securely:\n\n" +
                "• Camera: To capture facial images for anti-spoofing liveness checks and on-device face recognition.\n\n" +
                "• Location: Strictly used during attendance check-in/out to verify you are within authorized organization premises (geofencing).\n\n" +
                "Biometric templates are stored securely and never sold or shared with third-party advertisers.\n\n" +
                "Learn more at https://tapinx.in/privacy-policy"
            )
            .setPositiveButton("Agree & Continue") { _, _ ->
                SecurePreferences.get(applicationContext)
                    .edit()
                    .putBoolean("privacy_disclosure_accepted", true)
                    .apply()
                ActivityCompat.requestPermissions(this, ungranted.toTypedArray(), REQUEST_PERMISSIONS)
            }
            .setNeutralButton("Privacy Policy") { _, _ ->
                try {
                    startActivity(Intent(Intent.ACTION_VIEW, Uri.parse("https://tapinx.in/privacy-policy")))
                } catch (_: Exception) {}
            }
            .setNegativeButton("Not Now", null)
            .setCancelable(false)
            .show()
    }

    private fun promptEnableLocationSettings() {
        val hasFine = ContextCompat.checkSelfPermission(this, Manifest.permission.ACCESS_FINE_LOCATION) == PackageManager.PERMISSION_GRANTED
        val hasCoarse = ContextCompat.checkSelfPermission(this, Manifest.permission.ACCESS_COARSE_LOCATION) == PackageManager.PERMISSION_GRANTED
        if (!hasFine && !hasCoarse) return

        try {
            val locationRequest = LocationRequest.Builder(Priority.PRIORITY_HIGH_ACCURACY, 10000L)
                .setMinUpdateIntervalMillis(5000L)
                .build()

            val builder = LocationSettingsRequest.Builder()
                .addLocationRequest(locationRequest)
                .setAlwaysShow(true)

            val client = LocationServices.getSettingsClient(this)
            val task = client.checkLocationSettings(builder.build())

            task.addOnFailureListener { exception ->
                if (exception is ResolvableApiException) {
                    try {
                        exception.startResolutionForResult(this@LoginActivity, REQUEST_CHECK_SETTINGS)
                    } catch (e: IntentSender.SendIntentException) {
                        e.printStackTrace()
                    }
                }
            }
        } catch (e: Exception) {
            e.printStackTrace()
        }
    }

    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode == REQUEST_CHECK_SETTINGS) {
            if (resultCode != RESULT_OK) {
                Toast.makeText(this, "Device location is recommended for geofenced attendance kiosk.", Toast.LENGTH_SHORT).show()
            }
        }
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == REQUEST_PERMISSIONS) {
            val fineIdx = permissions.indexOf(Manifest.permission.ACCESS_FINE_LOCATION)
            val coarseIdx = permissions.indexOf(Manifest.permission.ACCESS_COARSE_LOCATION)
            val fineGranted = fineIdx != -1 && grantResults.getOrNull(fineIdx) == PackageManager.PERMISSION_GRANTED
            val coarseGranted = coarseIdx != -1 && grantResults.getOrNull(coarseIdx) == PackageManager.PERMISSION_GRANTED

            if (fineGranted || coarseGranted) {
                promptEnableLocationSettings()
            }
        }
    }
}
