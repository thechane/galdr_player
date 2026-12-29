#pragma once
#include <SDL3/SDL.h>
#include <cstdint>
namespace galdr {
// Physical phase-runtime mailbox, shared with src/game/save_contract.bas.
inline constexpr uint32_t save_command_address = 130 * 8192 + 3587;
// Commit (5) and complete (10) write persistent checkpoints; defer desktop actions until they finish.
inline constexpr bool save_command_writes(uint8_t command) {
    return command == 5 || command == 10;
}
// Actions returned by the modal menu for the emulator loop to apply.
enum class Action { None, Reset, Tiny, Small, Medium, Big, Bigger, Fullscreen, Quit };
// Latch a request from a host input callback.
void request_menu();
// Consume a request once the emulator is ready to display the menu.
bool menu_requested();
// Present game options and return the selected action.
Action show_menu(SDL_Window* window, bool fullscreen);
// Fit the selected scale to the current display.
void set_window_size(SDL_Window* window, int logical_width, int logical_height, Action size);
// Consume right-click events to request game options.
bool mouse_event(const SDL_Event& event);
// Gate demo startup on the user accepting the edition limits.
bool confirm_demo(SDL_Window* window);
// Own the GALDR startup and emulator session lifecycle.
int run();
}
