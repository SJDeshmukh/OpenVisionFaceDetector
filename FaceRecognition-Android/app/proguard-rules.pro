# ============================================================================
# TapInX / OpenVision ProGuard / R8 Obfuscation & Shrinking Rules
# ============================================================================

# Keep line numbers for de-obfuscation with the private mapping file, but do not
# publish original source file names or package structure in production APKs.
-keepattributes LineNumberTable
-renamesourcefileattribute SourceFile
-repackageclasses 'x'
-adaptclassstrings
-keepattributes *Annotation*
-keepattributes Signature
-keepattributes InnerClasses,EnclosingMethod

# --- AndroidX & Google Components ---
-keep class androidx.appcompat.** { *; }
-keep class com.google.android.material.** { *; }
-keep class androidx.camera.** { *; }
-dontwarn androidx.camera.**

# --- Retrofit 2 & OkHttp 3 ---
-dontwarn retrofit2.**
-keep class retrofit2.** { *; }
-keepclasseswithmembers class * {
    @retrofit2.http.* <methods>;
}
-dontwarn okhttp3.**
-dontwarn okio.**
-keep class okhttp3.** { *; }
-keep interface okhttp3.** { *; }

# --- Gson & Serialized API Models ---
# Models must keep field names matching JSON keys
-keepclassmembers class * {
    @com.google.gson.annotations.SerializedName <fields>;
}
-keep class com.faceplugin.facerecognition.api.** { *; }
-keep class com.google.gson.** { *; }
-dontwarn com.google.gson.**

# --- ONNX Runtime & Native ML Libs ---
-keep class ai.onnxruntime.** { *; }
-dontwarn ai.onnxruntime.**
-keepclasseswithmembernames class * {
    native <methods>;
}

# --- Socket.IO & WebSockets ---
-keep class io.socket.** { *; }
-keep class io.socket.client.** { *; }
-keep class io.socket.engineio.client.** { *; }
-dontwarn io.socket.**

# --- Stream WebRTC ---
-keep class io.getstream.webrtc.** { *; }
-keep class org.webrtc.** { *; }
-dontwarn org.webrtc.**
-dontwarn io.getstream.webrtc.**

# --- MPAndroidChart ---
-keep class com.github.mikephil.charting.** { *; }
-dontwarn com.github.mikephil.charting.**

# --- Kotlin Coroutines ---
-keepnames class kotlinx.coroutines.internal.MainDispatcherFactory { *; }
-keepnames class kotlinx.coroutines.CoroutineExceptionHandler { *; }
-dontwarn kotlinx.coroutines.**

# --- Transition Button & SpinKit ---
-keep class com.royrodriguez.transitionbutton.** { *; }
-keep class com.github.ybq.android.spinkit.** { *; }

# --- WorkManager ---
-keep class androidx.work.** { *; }

# --- Firebase Messaging & Play Services ---
-keep class com.google.firebase.** { *; }
-keep class com.google.android.gms.** { *; }
-dontwarn com.google.firebase.**
-dontwarn com.google.android.gms.**

# Release builds must not leak operational details, model names, identifiers or
# API failures through logcat. Debug builds do not run R8 and keep their logs.
-assumenosideeffects class android.util.Log {
    public static *** v(...);
    public static *** d(...);
    public static *** i(...);
    public static *** w(...);
    public static *** e(...);
    public static *** wtf(...);
}
