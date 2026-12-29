"""Create an isolated GALDR source tree from pinned JNEXT v1.5.46.

The boot ROM is loaded from packaged resources at runtime.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import tempfile


_HASHES = {
    "src/main.cpp": "17cc582f82af9d6111364f526794f6f5d1ab18dbf8dd83fb9feb759e3805f620",
    "src/platform/config_keys.cpp": "478375dc534c8f0413acd353036917c4227abcbde25cf1dd6482312fb3941e4a",
    "src/platform/sdl_app.cpp": "8f8583ed0f117e8f9f67055001db39e11349646d92736f762e7c6cdcb578cff8",
}
_NATIVE = Path(__file__).resolve().parent.parent / "player" / "native"


def _replace(text: str, before: str, after: str) -> str:
    """Apply one upstream patch match, detecting source drift or ambiguous anchors."""
    if text.count(before) != 1:
        raise ValueError(f"JNEXT patch precondition failed: {before[:80]!r}")
    return text.replace(before, after, 1)


def prefer_bundled_spdlog(source: Path) -> None:
    """Prioritize JNEXT's pinned logging headers for compatible SDL builds."""
    cmake = source / "CMakeLists.txt"
    # SDL's system include directory can contain a different spdlog. A normal
    # include path gives the bundled headers priority over system headers.
    text = _replace(cmake.read_text(encoding="utf-8"),
                    'set(SPDLOG_SYSTEM_INCLUDES ON CACHE BOOL "" FORCE)',
                    'set(SPDLOG_SYSTEM_INCLUDES OFF CACHE BOOL "" FORCE)')
    cmake.write_text(text, encoding="utf-8")


def apply_m30_profile(source: Path, *, default_enabled: bool = False) -> None:
    """Map the M30 Xbox-compatible layout to GALDR actions on controller connector 1."""
    header = source / "src/input/gamepad_host.h"
    text = _replace(header.read_text(encoding="utf-8"),
                    "explicit GamepadHost(Joystick& joy) : dispatcher_(joy) {}",
                    "explicit GamepadHost(Joystick& joy);")
    text = _replace(text, "    JoystickDispatcher dispatcher_;",
                    """    // Consume connector-one events that need the M30-specific mapping.
    bool handle_m30_event(const SDL_Event& event);
    const bool m30_profile_;
    bool m30_c_held_ = false;
    JoystickDispatcher dispatcher_;""")
    header.write_text(text, encoding="utf-8")

    host = source / "src/input/gamepad_host.cpp"
    default = "true" if default_enabled else "false"
    text = _replace(host.read_text(encoding="utf-8"),
                    "GamepadHost::~GamepadHost()", """// Resolve the optional M30 profile once for this host controller dispatcher.
GamepadHost::GamepadHost(Joystick& joy)
    : m30_profile_([] {
        // Accept the explicit environment override or use the build default.
        const char* value = std::getenv("GALDR_M30_PROFILE");
        if (!value) return M30_DEFAULT;
        return value[0] == '1' && value[1] == '\\0';
    }()), dispatcher_(joy)
{
}

GamepadHost::~GamepadHost()""".replace("M30_DEFAULT", default))
    text = _replace(text, "void GamepadHost::close_slot(int s)\n{",
                    "void GamepadHost::close_slot(int s)\n{\n    // Clear trigger hysteresis when the first controller is disconnected.\n    if (s == 0) m30_c_held_ = false;")
    text = _replace(text, """        SDL_Joystick* js = SDL_GetGamepadJoystick(controllers_[slot]);
        if (js) dispatcher_.map_instance_to_slot(SDL_GetJoystickID(js), slot);""",
                    """        if (slot == 0 && m30_profile_) {
            Log::input()->info("8BitDo M30 profile active on joystick 1");
        }
        SDL_Joystick* js = SDL_GetGamepadJoystick(controllers_[slot]);
        if (js) dispatcher_.map_instance_to_slot(SDL_GetJoystickID(js), slot);""")
    text = _replace(text, "void GamepadHost::handle_event(const SDL_Event& e)\n{", """// Translate M30-specific buttons and trigger events for the first connector.
bool GamepadHost::handle_m30_event(const SDL_Event& e)
{
    if (!m30_profile_ || !controllers_[0]) return false;
    const SDL_JoystickID instance = held_instance(0);

    if (e.type == SDL_EVENT_GAMEPAD_AXIS_MOTION && e.gaxis.which == instance
        && e.gaxis.axis == SDL_GAMEPAD_AXIS_RIGHT_TRIGGER) {
        // The M30 Xbox-compatible layout exposes C as a trigger.
        // Separate press and release thresholds prevent noise from toggling Cancel.
        m30_c_held_ = e.gaxis.value >= 16384 || (m30_c_held_ && e.gaxis.value > 8192);
        dispatcher_.handle_button(0, SDL_GAMEPAD_BUTTON_EAST, m30_c_held_);
        return true;
    }

    if ((e.type != SDL_EVENT_GAMEPAD_BUTTON_DOWN && e.type != SDL_EVENT_GAMEPAD_BUTTON_UP)
        || e.gbutton.which != instance) return false;
    const bool pressed = e.type == SDL_EVENT_GAMEPAD_BUTTON_DOWN;
    switch (e.gbutton.button) {
    case SDL_GAMEPAD_BUTTON_SOUTH:
        dispatcher_.handle_button(0, SDL_GAMEPAD_BUTTON_WEST, pressed);  // MD A
        return true;
    case SDL_GAMEPAD_BUTTON_EAST:
        dispatcher_.handle_button(0, SDL_GAMEPAD_BUTTON_SOUTH, pressed); // MD B
        return true;
    case SDL_GAMEPAD_BUTTON_START:
    case SDL_GAMEPAD_BUTTON_DPAD_UP:
    case SDL_GAMEPAD_BUTTON_DPAD_DOWN:
    case SDL_GAMEPAD_BUTTON_DPAD_LEFT:
    case SDL_GAMEPAD_BUTTON_DPAD_RIGHT:
        return false;
    default:
        return true;
    }
}

void GamepadHost::handle_event(const SDL_Event& e)
{
    // Give the M30 mapping first refusal; use upstream dispatch for remaining events.
    if (handle_m30_event(e)) return;""")
    host.write_text(text, encoding="utf-8")


def prepare_source(source, destination) -> Path:
    """Stage pinned JNEXT with GALDR-specific UI, provisioning and input integration.

    Destination must not exist or be inside the source checkout. Failure leaves
    no destination. Recursive dependencies must already be present in source.
    """
    source = Path(source).resolve(strict=True)
    destination = Path(destination).resolve()
    if destination.exists():
        raise FileExistsError(destination)
    if source == destination or source in destination.parents or destination in source.parents:
        raise ValueError("Source and destination must be separate trees")
    # Check the upstream patch anchors before copying or modifying any source.
    for name, expected in _HASHES.items():
        path = source / name
        canonical = path.read_bytes().replace(b"\r\n", b"\n")
        if hashlib.sha256(canonical).hexdigest() != expected:
            raise ValueError(f"Unexpected JNEXT version or modified source: {name}")
    for path in ("third_party/fatfs", "third_party/spdlog", "third_party/fuse-z80"):
        if not (source / path).is_dir() or not any((source / path).iterdir()):
            raise ValueError(f"Missing recursive dependency: {path}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".galdr-source-", dir=destination.parent) as temporary:
        copy = Path(temporary) / "source"
        shutil.copytree(source, copy, symlinks=True, ignore=shutil.ignore_patterns(".git"))
        apply_m30_profile(copy, default_enabled=True)
        prefer_bundled_spdlog(copy)
        # Remove the embedded IPL from both build input and corresponding source.
        (copy / "roms/nextboot.rom").unlink()
        core = copy / "src/core/CMakeLists.txt"
        core_text = core.read_text(encoding="utf-8")
        begin = core_text.index("# ---------------------------------------------------------------------------\n# Embed roms/nextboot.rom")
        end = core_text.index("# ---------------------------------------------------------------------------\n# Vendored ChaN FatFs", begin)
        core_text = core_text[:begin] + core_text[end:]
        core_text = _replace(core_text, "${SOURCES} ${FATFS_SOURCES} ${NEXTBOOT_ROM_GEN}", "${SOURCES} ${FATFS_SOURCES}")
        core.write_text(core_text, encoding="utf-8")
        (copy / "src/core/embedded_nextboot_rom.h").write_text(
            '#pragma once\n#include <cstddef>\n#include <cstdint>\n'
            'namespace galdr { const uint8_t* boot_data(); std::size_t boot_size(); }\n'
            '// Preserve JNEXT\'s ROM accessor interface using the packaged runtime IPL.\n'
            'inline const uint8_t* embedded_nextboot_rom_data() { return galdr::boot_data(); }\n'
            '// Report the runtime IPL length through the existing core API.\n'
            'inline std::size_t embedded_nextboot_rom_size() { return galdr::boot_size(); }\n', encoding="utf-8")
        # Parameterize storage and the distribution URL while retaining upstream download backends.
        provision_header = copy / "src/core/sdcard_provisioner.h"
        text = provision_header.read_text(encoding="utf-8")
        text = _replace(text, "struct ProvisionOptions {", """struct ProvisionOptions {
    std::string storage_directory;
    std::string prepared_image;
    std::string raw_image_name;
    std::string distro_url;""")
        provision_header.write_text(text, encoding="utf-8")
        provision_source = copy / "src/core/sdcard_provisioner.cpp"
        text = provision_source.read_text(encoding="utf-8")
        text = _replace(text, "const std::string dir   = default_sdcard_dir();",
                        "const std::string dir = opts.storage_directory.empty() ? default_sdcard_dir() : opts.storage_directory;")
        text = _replace(text, "const std::string raw   = default_sdcard_raw_image_path();",
                        'const std::string raw = dir + "/" + (opts.raw_image_name.empty() ? kImageFileName : opts.raw_image_name);')
        text = _replace(text, "    fixed = default_sdcard_image_path();   // the name in use: see card_name_in",
                        '    fixed = opts.prepared_image.empty() ? dir + "/" + card_name_in(dir) : opts.prepared_image;')
        text = _replace(text, "if (opts.force_download) fixed = default_sdcard_new_image_path();",
                        'if (opts.force_download && opts.prepared_image.empty()) fixed = dir + "/" + kFixedImageFileName;')
        text = _replace(text, "r.path   = default_sdcard_image_path();   // the new card was installed under the new name, whatever the old one was called",
                        'r.path   = opts.prepared_image.empty() ? dir + "/" + card_name_in(dir) : opts.prepared_image;')
        text = _replace(text, "(env_url && *env_url) ? std::string(env_url) : std::string(kDistroUrl);",
                        "!opts.distro_url.empty() ? opts.distro_url : "
                        "((env_url && *env_url) ? std::string(env_url) : std::string(kDistroUrl));")
        provision_source.write_text(text, encoding="utf-8")
        # Preserve the upstream entry source and install the dedicated GALDR startup path.
        main = copy / "src/main.cpp"
        original = main.read_text(encoding="utf-8")
        original = _replace(original, "int main(int argc, char* argv[]) {", "int jnext_main(int argc, char* argv[]) {")
        (copy / "src/galdr_upstream_main.cpp").write_text(original, encoding="utf-8")
        shutil.copy2(_NATIVE / "main.cpp", main)
        shutil.copy2(_NATIVE / "player.cpp", copy / "src/galdr_player.cpp")
        shutil.copy2(_NATIVE / "player.h", copy / "src/galdr_player.h")
        (copy / "src/galdr_edition.h").write_text("#pragma once\n#define GALDR_DEMO false\n#define GALDR_DEMO_MAX_ROUNDS 5\n#define GALDR_DEMO_CREATURES 6\n", encoding="utf-8")
        cmake = copy / "CMakeLists.txt"
        text = cmake.read_text(encoding="utf-8")
        text = _replace(text, "add_executable(jnext src/main.cpp)", "add_executable(jnext src/main.cpp src/galdr_player.cpp)")
        cmake.write_text(text, encoding="utf-8")
        # Supply direct standard-library includes needed by the supported toolchains.
        ram = copy / "src/memory/ram.cpp"
        text = ram.read_text(encoding="utf-8")
        ram.write_text(_replace(text, "#include <cstring>", "#include <algorithm>\n#include <cstring>"),
                       encoding="utf-8")
        zrcp = copy / "src/remote/zrcp/zrcp_server.cpp"
        text = zrcp.read_text(encoding="utf-8")
        zrcp.write_text(_replace(text, "#include <cstdio>", "#include <cstdio>\n#include <cstdlib>"),
                        encoding="utf-8")
        # Defer desktop close and menu requests while the guest is saving.
        input_header = copy / "src/platform/sdl_input.h"
        text = input_header.read_text(encoding="utf-8")
        text = _replace(text, "    std::function<void()> on_quit;",
                        "    std::function<void()> on_quit;\n    std::function<bool()> defer_quit;")
        input_header.write_text(text, encoding="utf-8")
        input_source = copy / "src/platform/sdl_input.cpp"
        text = input_source.read_text(encoding="utf-8")
        text = _replace(text, "        case SDL_EVENT_QUIT:\n",
                        "        case SDL_EVENT_QUIT:\n            if (defer_quit && defer_quit()) break;\n")
        input_source.write_text(text, encoding="utf-8")
        app_header = copy / "src/platform/sdl_app.h"
        text = app_header.read_text(encoding="utf-8")
        text = _replace(text, "private:\n    SdlDisplay display_;", """private:
    // Check the guest mailbox before interrupting persistent checkpoint writes.
    bool galdr_save_active();
    bool galdr_quit_pending_ = false;
    SdlDisplay display_;""")
        app_header.write_text(text, encoding="utf-8")
        app = copy / "src/platform/sdl_app.cpp"
        text = app.read_text(encoding="utf-8")
        text = _replace(text, '#include "sdl_app.h"', '#include "sdl_app.h"\n#include "galdr_player.h"')
        start = text.index('        // GH #321 — quick-snapshot chords:')
        end = text.index('        // Issue #122 — through the issue-#120 minimum-hold latch', start)
        text = text[:start] + '''        // Reserve F12 for GALDR options and suppress upstream emulator shortcuts.
        if (sc == SDL_SCANCODE_F12) {
            if (pressed) galdr::request_menu();
            return;
        }
        if (sc >= SDL_SCANCODE_F1 && sc <= SDL_SCANCODE_F11) return;
''' + text[end:]
        text = _replace(text, '    input_.on_mouse = [this](const SDL_Event& e) {\n', '''    input_.on_mouse = [this](const SDL_Event& e) {
        if (galdr::mouse_event(e)) return;
''')
        text = _replace(text, '    input_.on_quit = [this]() { run_end_.set(run_end::window_closed()); running_ = false; };', """    input_.on_quit = [this]() { run_end_.set(run_end::window_closed()); running_ = false; };
    // Keep the emulation loop alive until a pending checkpoint write clears.
    input_.defer_quit = [this]() {
        if (!galdr_save_active()) return false;
        galdr_quit_pending_ = true;
        return true;
    };""")
        text = _replace(text, 'bool SdlApp::tick(uint32_t& sleep_ms) {', """// Read the physical guest save mailbox once the pending load has completed.
bool SdlApp::galdr_save_active() {
    return load_countdown_ < 0 && galdr::save_command_writes(emulator_.ram().read(galdr::save_command_address));
}

bool SdlApp::tick(uint32_t& sleep_ms) {""")
        text = _replace(text, '    if (!input_.poll()) return false;\n', '''    if (!input_.poll()) return false;
    // Deliver a deferred close as soon as the guest releases its write command.
    if (galdr_quit_pending_ && !galdr_save_active()) {
        if (input_.on_quit) input_.on_quit();
        return false;
    }
    // Delay modal options until guest writes finish, then release input and suspend audio.
    if (!galdr_save_active() && galdr::menu_requested()) {
        if (input_.on_keyboard_lost) input_.on_keyboard_lost();
        audio_.shutdown();
        const auto action = galdr::show_menu(display_.window(), display_.is_fullscreen());
        if (action == galdr::Action::Quit) {
            if (input_.on_quit) input_.on_quit();
            return false;
        }
        // Resume audio before applying the selected reset or display action.
        audio_.init();
        if (action == galdr::Action::Reset) cold_boot(config_.load_file);
        else if (action == galdr::Action::Fullscreen) display_.toggle_fullscreen();
        else if (action >= galdr::Action::Tiny && action <= galdr::Action::Bigger) {
            if (display_.is_fullscreen()) {
                display_.toggle_fullscreen();
                SDL_SyncWindow(display_.window());
            }
            if (!(SDL_GetWindowFlags(display_.window()) & SDL_WINDOW_FULLSCREEN))
                galdr::set_window_size(display_.window(), NATIVE_W, DISPLAY_H, action);
        }
        display_.request_redraw();
    }
''')
        text = _replace(text, '    wire_script_keys(key_router_, *debugger_);', '    // GALDR does not expose script shortcuts.')
        text = _replace(text, '    if (on == mouse_captured_) return;', '    if (on) return;\n    if (on == mouse_captured_) return;')
        # Keep JNext's real SDL gamepad path, excluding its test-only environment hook.
        text = _replace(text, '    GamepadHost::attach_test_devices_from_env();', '    // GALDR uses physical host gamepads.')
        text = _replace(text, '            // CAP-SRC — the program', """            // The bundled player boots directly into GALDR. Expose all four
            // actions from its first host controller on the emulated $1F port.
            auto& nextreg = emulator_.nextreg();
            nextreg.write(0x05, (nextreg.cached(0x05) & ~0xc8) | 0x48);
            // CAP-SRC — the program""")
        begin = text.index('    input_.on_mouse = [this](const SDL_Event& e) {')
        end = text.index('    };', begin) + len('    };')
        text = text[:begin] + '    // Route host mouse input to GALDR options.\n    input_.on_mouse = [](const SDL_Event& e) { galdr::mouse_event(e); };' + text[end:]
        app.write_text(text, encoding="utf-8")
        # Keep the dedicated window title, black margins and successful fullscreen state in sync.
        display = copy / "src/platform/sdl_display.cpp"
        text = display.read_text(encoding="utf-8")
        text = _replace(text, '#include "sdl_display.h"', '#include "sdl_display.h"\n#include "galdr_player.h"')
        text = _replace(text, '    SDL_RenderClear(renderer_);', '    SDL_SetRenderDrawColor(renderer_, 0, 0, 0, 255);\n    SDL_RenderClear(renderer_);')
        text = _replace(text, '#else\n    window_ = SDL_CreateWindow(JNEXT_WINDOW_TITLE,', '#else\n    window_ = SDL_CreateWindow("GALDR",')
        text = _replace(text, '    fullscreen_ = !fullscreen_;\n', '')
        text = _replace(text, '    SDL_SetWindowFullscreen(window_, fullscreen_);',
                        '    if (SDL_SetWindowFullscreen(window_, !fullscreen_)) fullscreen_ = !fullscreen_;')
        display.write_text(text, encoding="utf-8")
        (copy / "GALDR-NEXTBOOT-LEGAL-REVIEW.txt").write_text(
            "No boot ROM is embedded. The player loads the bundled 8192-byte IPL from dat/system/nextboot.rom.\n", encoding="utf-8")
        if os.name == "nt":
            # Windows can refuse to move a populated directory. Reserve the
            # destination before copying so cleanup only touches our own tree.
            destination.mkdir()
            try:
                shutil.copytree(copy, destination, symlinks=True, dirs_exist_ok=True)
            except BaseException:
                shutil.rmtree(destination)
                raise
        else:
            copy.rename(destination)
    return destination
