#include "galdr_player.h"
#include <SDL3/SDL_main.h>

// Only internally constructed arguments reach the upstream command parser.
// The player deliberately ignores command-line arguments from its caller.
int main(int, char**) { return galdr::run(); }
