# Python bridge: Chaquopy resolves these by name at runtime.
-keep class com.chaquopy.** { *; }
-dontwarn com.chaquopy.**

# WebRTC calls into Java from native code and reflects on observer types.
-keep class org.webrtc.** { *; }
-dontwarn org.webrtc.**

# The app talks to itself through reflection-free Kotlin, but keep the
# entry points / Android components that the framework instantiates.
-keep class com.example.sec.** { *; }
