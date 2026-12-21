# PlatformIO pre-build script for the kiosk.
# 1. LVGL ships ARM-only assembly (Helium/NEON blend) that the ESP32's Xtensa
#    assembler can't build. Skip those .S files; nothing uses them here.
# 2. Arduino-ESP32 core 3.x+/4.x: the WiFi library includes Network.h, but the
#    library finder doesn't pass the Network library's path to it. Add it here
#    (a build_flags -I path loses its backslashes on Windows).
import os

Import("env")


def skip_arm_asm(env, node):
    path = node.get_path().replace("\\", "/")
    if path.endswith(".S") and "/lvgl/" in path:
        return None
    return node


env.AddBuildMiddleware(skip_arm_asm, "*.S")

fw = env.PioPlatform().get_package_dir("framework-arduinoespressif32")
if fw:
    env.Append(CPPPATH=[os.path.join(fw, "libraries", "Network", "src")])
