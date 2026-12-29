#include "galdr_player.h"
#include <SDL3/SDL_main.h>

// Enter the dedicated GALDR startup path with its internally configured emulator.
// Caller arguments are ignored to keep startup under the player's control.
int main(int, char**) { return galdr::run(); }
