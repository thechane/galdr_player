#pragma once
#include <SDL3/SDL.h>
#include <cstdint>
namespace galdr {
// Physical phase-runtime mailbox, shared with src/game/save_contract.bas.
inline constexpr uint32_t save_command_address = 130 * 8192 + 3587;
inline constexpr bool save_command_writes(uint8_t command) {
    return command == 5 || command == 10;
}
enum class Action { None, Reset, Tiny, Small, Medium, Big, Bigger, Fullscreen, Quit };
void request_menu();
bool menu_requested();
Action show_menu(SDL_Window* window, bool fullscreen);
void set_window_size(SDL_Window* window, int logical_width, int logical_height, Action size);
bool mouse_event(const SDL_Event& event);
bool confirm_demo(SDL_Window* window);
int run();
}
