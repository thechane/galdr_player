#include "galdr_player.h"
#include "core/fat32_image.h"
#include "core/sdcard_provisioner.h"
#include "save/zip_interchange.h"
#include "platform/sdl_app.h"
#include "core/log.h"
#include "core/sha256.h"
#include "galdr_edition.h"
#include <algorithm>
#include <atomic>
#include <cctype>
#include <chrono>
#include <cstdint>
#include <filesystem>
#include <cstdio>
#include <fstream>
#include <future>
#include <set>
#include <stdexcept>
#include <string>
#include <vector>
#include <zlib.h>

int jnext_main(int argc, char** argv);
namespace fs = std::filesystem;
namespace galdr {
namespace {
bool menu = false;
struct Dialog { std::atomic<bool> done{false}; std::string path; std::string error; };
// Publish the asynchronous file-dialog result so the waiting SDL thread can resume.
void SDLCALL picked(void* user, const char* const* files, int) {
    auto* d = static_cast<Dialog*>(user);
    if (!files) d->error = SDL_GetError();
    else if (*files) d->path = *files;
    d->done.store(true, std::memory_order_release);
}
// Report startup or setup failures to both the console and the player user.
void error(const std::string& message) {
    std::fprintf(stderr, "GALDR: %s\n", message.c_str());
    SDL_ShowSimpleMessageBox(SDL_MESSAGEBOX_ERROR, "GALDR", message.c_str(), nullptr);
}
// Offer the manual System/Next ZIP or image fallback while pumping SDL events.
std::string choose_system_file() {
    static const SDL_DialogFileFilter filters[]={{"Next system ZIP or image","zip;img"}};
    Dialog d;
    SDL_ShowOpenFileDialog(picked, &d, nullptr, filters, 1, nullptr, false);
    while (!d.done.load(std::memory_order_acquire)) {
        SDL_Event e;
        SDL_WaitEventTimeout(&e, 50);
    }
    if (!d.error.empty()) error("The system file dialog could not open: " + d.error);
    return d.path;
}
// Normalize names for case-insensitive archive matching and collision detection.
std::string lower(std::string s) {
    for (char& c : s) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
    return s;
}
// Decode little-endian ZIP fields without relying on host alignment or byte order.
uint16_t u16(const uint8_t* p) { return uint16_t(p[0]) | uint16_t(p[1]) << 8; }
// Decode four-byte ZIP fields using the same little-endian representation.
uint32_t u32(const uint8_t* p) { return uint32_t(u16(p)) | uint32_t(u16(p+2)) << 16; }
// Read bounded inputs into memory for ZIP processing, hashing or ROM loading.
std::vector<uint8_t> read_file(const fs::path& p, uint64_t max) {
    const auto size = fs::file_size(p);
    if (size > max) throw std::runtime_error("File is too large.");
    std::ifstream in(p, std::ios::binary);
    std::vector<uint8_t> b(static_cast<size_t>(size));
    if (!in || (size && !in.read(reinterpret_cast<char*>(b.data()), size)))
        throw std::runtime_error("Could not read the selected file.");
    return b;
}
struct Entry { std::string name; uint32_t expanded; uint32_t attrs; uint16_t made; };
// Independently check central-directory metadata which JNEXT's reader does not
// expose, including Unix file types. The reader validates headers and CRCs.
std::vector<Entry> central(const std::vector<uint8_t>& b) {
    if (b.size() < 22) throw std::runtime_error("Invalid ZIP archive.");
    size_t end = b.size() - 22, first = b.size() > 65557 ? b.size() - 65557 : 0;
    for (;;) {
        if (u32(&b[end]) == 0x06054b50 && end + 22 + u16(&b[end+20]) == b.size()) break;
        if (end == first) throw std::runtime_error("ZIP directory is missing.");
        --end;
    }
    if (u16(&b[end+4]) || u16(&b[end+6]) || u16(&b[end+8]) != u16(&b[end+10]))
        throw std::runtime_error("Multi-part ZIP archives are unsupported.");
    size_t count = u16(&b[end+10]), offset = u32(&b[end+16]), length = u32(&b[end+12]);
    if (count > 10000 || offset > end || length > end-offset || offset+length != end)
        throw std::runtime_error("ZIP directory exceeds its bounds.");
    std::vector<Entry> result;
    size_t p = offset;
    for (size_t i = 0; i < count; ++i) {
        if (p + 46 > end || u32(&b[p]) != 0x02014b50) throw std::runtime_error("Invalid ZIP directory.");
        size_t n = u16(&b[p+28]), x = u16(&b[p+30]), c = u16(&b[p+32]);
        if (n == 0 || n+x+c > end-p-46) throw std::runtime_error("Invalid ZIP entry.");
        result.push_back({std::string(reinterpret_cast<const char*>(&b[p+46]), n), u32(&b[p+24]), u32(&b[p+38]), u16(&b[p+4])});
        p += 46+n+x+c;
    }
    if (p != end) throw std::runtime_error("Invalid ZIP directory length.");
    return result;
}
// Reject unsafe paths, case collisions and special files before private extraction.
void check_name(const Entry& e, std::set<std::string>& seen) {
    const auto& s = e.name;
    if (s.empty() || s[0]=='/' || s.find('\\') != s.npos || s.find(':') != s.npos || s.find('\0') != s.npos)
        throw std::runtime_error("ZIP contains an unsafe path.");
    bool dir = s.back()=='/';
    std::string name = dir ? s.substr(0, s.size()-1) : s;
    if (name.empty()) throw std::runtime_error("ZIP contains an unsafe path.");
    size_t p = 0;
    while (p < name.size()) {
        size_t q = name.find('/',p); if (q == name.npos) q=name.size();
        std::string part = name.substr(p,q-p);
        if (part.empty() || part=="." || part==".." || part.back()=='.' || part.back()==' ' ||
            part.find_first_of("<>\"|?*") != part.npos)
            throw std::runtime_error("ZIP contains an unsafe filename.");
        for (unsigned char ch : part) if (ch < 32 || ch >= 127) throw std::runtime_error("ZIP filenames must use printable ASCII.");
        p=q+1;
    }
    if (!seen.insert(lower(name)).second) throw std::runtime_error("ZIP contains duplicate or case-colliding paths.");
    unsigned mode = (e.attrs >> 16) & 0170000;
    if ((e.made >> 8) == 3 && mode && mode != 0100000 && mode != 0040000)
        throw std::runtime_error("ZIP links and special files are not allowed.");
    if ((e.attrs & 0x400) != 0) throw std::runtime_error("ZIP links are not allowed.");
}
// Create parent directories and write private setup or game files, reporting failures.
void write(const fs::path& p, const std::vector<uint8_t>& b) {
    fs::create_directories(p.parent_path());
    std::ofstream out(p, std::ios::binary | std::ios::trunc);
    if (!out || (!b.empty() && !out.write(reinterpret_cast<const char*>(b.data()), b.size())))
        throw std::runtime_error("Could not write private files.");
}
// Validate and extract the guest game into staging, returning the NEX path relative to it.
fs::path extract_game(const fs::path& archive, const fs::path& dest) {
    auto bytes = read_file(archive, 256ull*1024*1024);
    auto meta = central(bytes);
    jnext::zip::InterchangeReader reader(128ull*1024*1024);
    std::string why;
    if (!reader.open(bytes.data(), bytes.size(), why) || reader.entries().size() != meta.size())
        throw std::runtime_error("Could not open game ZIP: " + why);
    std::set<std::string> names;
    uint64_t total=0; fs::path nex; size_t files=0;
    for (size_t i=0;i<meta.size();++i) {
        auto& m=meta[i]; auto& e=reader.entries()[i];
        check_name(m,names);
        if (e.name != m.name || (total += m.expanded) > 512ull*1024*1024) throw std::runtime_error("Game ZIP exceeds its size limit.");
        if (e.is_directory()) { fs::create_directories(dest / fs::u8path(m.name)); continue; }
        std::vector<uint8_t> contents;
        if (!reader.read(e, contents, why)) throw std::runtime_error("Invalid game ZIP: " + why);
        fs::path path = dest / fs::u8path(m.name);
        write(path, contents); ++files;
        if (lower(path.filename().string()) == "galdr.nex") {
            if (!nex.empty() || contents.size()<8 || std::string(contents.begin(),contents.begin()+4)!="Next")
                throw std::runtime_error("Game ZIP has an invalid or duplicate galdr.nex.");
            nex=path;
        }
    }
    if (nex.empty() || files<2 || !fs::is_directory(nex.parent_path()/"assets")) throw std::runtime_error("GALDR.zip is invalid: it must contain galdr.nex and its assets.");
    return fs::relative(nex,dest);
}
std::vector<uint8_t> boot;
fs::path state;
fs::path firmware;
fs::path package_directory;
struct Lock {
    fs::path path;
    // Acquire exclusive ownership of the runtime directory to prevent overlapping player sessions.
    explicit Lock(fs::path p):path(std::move(p)) {
        if (!fs::create_directory(path)) throw std::runtime_error("GALDR is already running, or its previous run ended unexpectedly. Close GALDR before removing the running.lock folder in its data directory.");
    }
    // Release the running marker on normal exit or exception unwinding.
    ~Lock(){ std::error_code ec; fs::remove(path,ec); }
};
// Replace the extracted game using a backup so a failed promotion can restore the previous tree.
void commit(const fs::path& stage,const fs::path& target) {
    fs::path backup=target; backup += ".previous";
    if(fs::exists(backup)) {
        if(!fs::exists(target)) fs::rename(backup,target);
        else fs::remove_all(backup);
    }
    if(fs::exists(target)) fs::rename(target,backup);
    try { fs::rename(stage,target); }
    catch(...) { if(fs::exists(backup)) fs::rename(backup,target); throw; }
    fs::remove_all(backup);
}
// Locate the cached NEX alongside its assets to reuse the extraction or recover save slots.
fs::path find_game() {
    const auto root=state/"game";
    if(!fs::exists(root)) return {};
    for(const auto& e:fs::recursive_directory_iterator(root))
        if(e.is_regular_file() && lower(e.path().filename().string())=="galdr.nex" && fs::is_directory(e.path().parent_path()/"assets")) return e.path();
    return {};
}
// Refresh the private game extraction when the ZIP digest changes, preserving existing save slots.
fs::path prepare_game() {
    const auto archive = package_directory / "GALDR.zip";
    if (!fs::is_regular_file(archive)) throw std::runtime_error("GALDR.zip is missing from the installation. Reinstall GALDR.");
    const auto bytes = read_file(archive, 256ull*1024*1024);
    const auto digest = sdcard::sha256_hex(bytes);
    if (digest.empty()) throw std::runtime_error("Could not verify GALDR.zip.");
    std::string cached;
    {
        // Windows can block renaming game while its receipt is open.
        std::ifstream receipt(state/"game"/".sha256");
        std::getline(receipt, cached);
    }
    auto game = find_game();
    if (cached == digest && !game.empty()) return game;
    auto stage = state/"game.new";
    fs::remove_all(stage); fs::create_directory(stage);
    try {
        auto relative = extract_game(archive, stage);
        // Game updates replace code and assets while save slots belong to the
        // player's data directory and must survive the replacement.
        auto old_game = game.parent_path();
        if (!game.empty() && fs::is_directory(old_game)) {
            for (int slot = 1; slot <= 10; ++slot) {
                char name[32];
                std::snprintf(name, sizeof(name), "slot%02d.sav", slot);
                auto source = old_game/"assets"/"saves"/name;
                auto target = stage/relative.parent_path()/"assets"/"saves"/name;
                if (fs::is_regular_file(source)) {
                    fs::create_directories(target.parent_path());
                    fs::copy_file(source, target, fs::copy_options::overwrite_existing);
                }
            }
        }
        const std::string line = digest + "\n";
        write(stage/".sha256", std::vector<uint8_t>(line.begin(), line.end()));
        commit(stage, state/"game");
        return state/"game"/relative;
    } catch (...) { fs::remove_all(stage); throw; }
}
// Prepare a user-selected System/Next ZIP or image in staging before installing the FAT32 image.
void import_system(const fs::path& selected) {
    auto stage=firmware/"system/.galdr-import"; fs::remove_all(stage); fs::create_directory(stage);
    try {
        auto raw=stage/"next-system.img";
        std::string why;
        if(lower(selected.extension().string())==".zip") {
            auto bytes=read_file(selected,1024ull*1024*1024);
            auto metadata=central(bytes); std::set<std::string> names;
            for(const auto& entry:metadata) check_name(entry,names);
            jnext::zip::InterchangeReader reader(2ull*1024*1024*1024);
            if(!reader.open(bytes.data(),bytes.size(),why)) throw std::runtime_error(why);
            const jnext::zip::InterchangeEntry* found=nullptr;
            for(const auto& entry:reader.entries()) if(lower(fs::u8path(entry.name).filename().string())==sdcard::kImageFileName) {
                if(found) throw std::runtime_error("System ZIP contains duplicate images.");
                found=&entry;
            }
            if(!found) throw std::runtime_error("Choose the official Next system distribution ZIP.");
            std::vector<uint8_t> data;
            if(!reader.read(*found,data,why)) throw std::runtime_error(why);
            write(raw,data);
        } else {
            if(fs::file_size(selected)>2ull*1024*1024*1024) throw std::runtime_error("System image exceeds 2 GiB.");
            fs::copy_file(selected,raw);
        }
        if(!sdcard::patch_image_fat32(raw.u8string(),why)) throw std::runtime_error(why);
        fs::rename(raw, firmware/"system/next-system.img");
        fs::remove_all(stage);
    } catch (...) { fs::remove_all(stage); throw; }
}

// Run setup on a worker while SDL renders progress and accepts cancellation during downloads.
template<class Work>
void setup_progress(const char* initial_status, bool can_cancel, Work work) {
    std::unique_ptr<SDL_Window, decltype(&SDL_DestroyWindow)> window(
        SDL_CreateWindow("GALDR setup", 640, 112, SDL_WINDOW_HIGH_PIXEL_DENSITY), SDL_DestroyWindow);
    if (!window) throw std::runtime_error(std::string("Could not show setup progress: ") + SDL_GetError());
    std::unique_ptr<SDL_Renderer, decltype(&SDL_DestroyRenderer)> renderer(
        SDL_CreateRenderer(window.get(), "software"), SDL_DestroyRenderer);
    if (!renderer) throw std::runtime_error(std::string("Could not draw setup progress: ") + SDL_GetError());
    SDL_SetRenderLogicalPresentation(renderer.get(), 640, 112, SDL_LOGICAL_PRESENTATION_LETTERBOX);
    SDL_SetRenderScale(renderer.get(), 2.0f, 2.0f);
    std::atomic<uint64_t> downloaded{0}, total{0};
    std::atomic<bool> preparing{false}, cancelled{false};
    // The worker owns the provisioning work while the main thread owns SDL rendering.
    auto task = std::async(std::launch::async, [&] {
        work(downloaded, total, preparing, cancelled);
    });
    while (task.wait_for(std::chrono::milliseconds(0)) != std::future_status::ready) {
        SDL_Event event;
        while (SDL_PollEvent(&event)) {
            if (can_cancel && !preparing && (event.type == SDL_EVENT_QUIT ||
                event.type == SDL_EVENT_WINDOW_CLOSE_REQUESTED ||
                (event.type == SDL_EVENT_KEY_DOWN && event.key.key == SDLK_ESCAPE))) cancelled = true;
        }
        const auto size = total.load();
        const auto status = cancelled ? std::string("Cancelling download...")
            : preparing && can_cancel ? std::string("Preparing System/Next image...")
            : size ? "Downloading System/Next files (" +
                std::to_string(std::min(100, static_cast<int>(100.0 * downloaded.load() / size))) + "%)"
            : std::string(initial_status);
        SDL_SetRenderDrawColor(renderer.get(), 24, 24, 28, 255);
        SDL_RenderClear(renderer.get());
        SDL_SetRenderDrawColor(renderer.get(), 255, 255, 255, 255);
        SDL_RenderDebugText(renderer.get(), 12, 23, status.c_str());
        SDL_RenderPresent(renderer.get());
        SDL_Delay(40);
    }
    task.get();
}

// Remove temporary setup files without turning cleanup errors into a failed setup.
void clean_setup_directory(const fs::path& directory) {
    std::error_code ec;
    fs::remove_all(directory, ec);
    if (ec) Log::emulator()->warn("Could not clean setup files: {}", ec.message());
}

// Reuse a valid SD image or guide first-run download and import, allowing retry or cancellation.
bool setup_system(const fs::path& image) {
    const auto download = image.parent_path() / ".galdr-download";
    const auto import = image.parent_path() / ".galdr-import";
    clean_setup_directory(import);
    if (fs::is_regular_file(image)) {
        uint32_t partition = 0;
        if (fat32_find_partition(image.u8string(), partition)) {
            clean_setup_directory(download);
            return true;
        }
        fs::remove(image);
    }
    fs::create_directories(image.parent_path());
    std::string failure;
    for (;;) {
        const std::string message = "GALDR needs the ZX Spectrum Next operating system and ROMs. "
            "Download the official System/Next emulator distribution once, or locate its ZIP or image.\n\n"
            "For a manual download, choose the image for emulators at https://www.specnext.com/latestdistro/."
            + (failure.empty() ? std::string{} : "\n\n" + failure);
        SDL_MessageBoxButtonData buttons[] = {
            {SDL_MESSAGEBOX_BUTTON_RETURNKEY_DEFAULT, 1, failure.empty() ? "Download" : "Retry Download"},
            {0, 2, "Locate Files"}, {SDL_MESSAGEBOX_BUTTON_ESCAPEKEY_DEFAULT, 0, "Cancel"}};
        SDL_MessageBoxData box{SDL_MESSAGEBOX_INFORMATION, nullptr, "GALDR setup", message.c_str(), 3, buttons, nullptr};
        int selection = 0;
        if (!SDL_ShowMessageBox(&box, &selection) || selection <= 0) return false;
        try {
            if (selection == 2) {
                auto selected = choose_system_file();
                if (selected.empty()) continue;
                // Import has no cancellation protocol once image preparation begins.
                setup_progress("Importing System/Next files...", false, [&](auto&, auto&, auto& preparing, auto&) {
                    preparing = true;
                    import_system(fs::u8path(selected));
                });
            } else {
                const auto temporary = download / "next-system-prepared.img";
                fs::remove(temporary);
                // Bind JNEXT download and preparation callbacks to the progress window.
                setup_progress("Downloading System/Next files...", true, [&](auto& downloaded, auto& total, auto& preparing, auto& cancelled) {
                    sdcard::ProvisionOptions options;
                    options.storage_directory = download.u8string();
                    options.raw_image_name = "next-system-original.img";
                    options.prepared_image = temporary.u8string();
                    options.distro_url = "https://downloads.specnext.com/distro/26.11a/sn-emulator-26.11a.zip";
                    options.auto_confirm = true;
                    // Publish byte counts and let the downloader stop on cancellation.
                    options.progress = [&](uint64_t done, uint64_t size) {
                        downloaded = done;
                        total = size;
                        return !cancelled.load();
                    };
                    // Mark the transition to image preparation, where cancellation is disabled.
                    options.busy = [&](const std::string&, const std::function<bool()>& prepare) {
                        if (cancelled) return false;
                        preparing = true;
                        return prepare();
                    };
                    const auto result = sdcard::provision_sd_card(options);
                    if (result.status != sdcard::ProvisionStatus::Ok)
                        throw std::runtime_error(result.error.empty() ? "Download cancelled." : result.error);
                    fs::rename(temporary, image);
                });
            }
            clean_setup_directory(download);
            return true;
        } catch (const std::exception& e) {
            failure = e.what();
            Log::emulator()->warn("Next system setup: {}", failure);
        }
    }
}
// Load the packaged 8 KiB IPL into memory for the emulator core, using the platform resource layout.
void load_boot() {
#ifdef __APPLE__
    const auto path = package_directory/"dat/system/nextboot.rom";
#else
    const auto path = firmware/"system/nextboot.rom";
#endif
    try {
        if (!fs::is_regular_file(path)) throw std::runtime_error("missing");
        boot = read_file(path, 8192);
        if (boot.size() != 8192) throw std::runtime_error("invalid");
    } catch (...) {
        throw std::runtime_error("GALDR installation error: dat/system/nextboot.rom is missing or invalid. Re-extract the complete GALDR package.");
    }
}
} // namespace
// Expose the loaded IPL bytes to JNEXT through its existing ROM accessor interface.
const uint8_t* boot_data(){return boot.data();}
// Expose the loaded IPL length so JNEXT can consume the runtime ROM.
std::size_t boot_size(){return boot.size();}
// Latch a menu request for the emulator loop to handle at a safe point.
void request_menu(){menu=true;}
// Consume the pending menu request so it is handled once.
bool menu_requested(){bool value=menu;menu=false;return value;}
// Translate right-click into a menu request and report whether the event was consumed.
bool mouse_event(const SDL_Event& event) {
    if(event.type==SDL_EVENT_MOUSE_BUTTON_DOWN && event.button.button==SDL_BUTTON_RIGHT) {menu=true;return true;}
    return false;
}
// Present edition limits and purchase options once before starting a demo session.
bool confirm_demo(SDL_Window* window) {
    if (!GALDR_DEMO) return true;
    const std::string message = "This demo is limited to " + std::to_string(GALDR_DEMO_MAX_ROUNDS) +
        " rounds and " + std::to_string(GALDR_DEMO_CREATURES) + " available creatures in the spellbook.\n\nEnjoy the demo! Purchase the full game at:\nhttps://thechane.itch.io/galdr";
    SDL_MessageBoxButtonData buttons[]={
        {SDL_MESSAGEBOX_BUTTON_RETURNKEY_DEFAULT,1,"Play demo"},
        {0,2,"Purchase"},
        {SDL_MESSAGEBOX_BUTTON_ESCAPEKEY_DEFAULT,0,"Quit"}};
    SDL_MessageBoxData data{SDL_MESSAGEBOX_INFORMATION,window,"GALDR DEMO",message.c_str(),3,buttons,nullptr};
    for (;;) {
        int id=0;
        if (!SDL_ShowMessageBox(&data,&id) || id==0) return false;
        if (id==1) return true;
        if (id==2) SDL_OpenURL("https://thechane.itch.io/galdr");
    }
}
// Return the requested game action from the modal options and screen-size dialogs.
Action show_menu(SDL_Window* window, bool fullscreen) {
    constexpr int screen_size = 100;
    const SDL_MessageBoxButtonData options[] = {
        {0, screen_size, "Screen Size"},
        {0, static_cast<int>(Action::Reset), "Reset"},
        {0, static_cast<int>(Action::Quit), "Quit"},
        {SDL_MESSAGEBOX_BUTTON_ESCAPEKEY_DEFAULT, 0, "Back"},
    };
    const SDL_MessageBoxButtonData sizes[] = {
        {0, static_cast<int>(Action::Tiny), "Tiny"},
        {0, static_cast<int>(Action::Small), "Small"},
        {0, static_cast<int>(Action::Medium), "Medium"},
        {0, static_cast<int>(Action::Big), "Big"},
        {0, static_cast<int>(Action::Bigger), "Bigger"},
        {0, static_cast<int>(Action::Fullscreen), fullscreen ? "Exit Full Screen" : "Full Screen"},
        {SDL_MESSAGEBOX_BUTTON_ESCAPEKEY_DEFAULT, 0, "Back"},
    };
    const SDL_MessageBoxData main_menu{
        SDL_MESSAGEBOX_INFORMATION, window, "GALDR", "Game Options", SDL_arraysize(options), options, nullptr};
    const SDL_MessageBoxData size_menu{
        SDL_MESSAGEBOX_INFORMATION, window, "GALDR", "Screen Size", SDL_arraysize(sizes), sizes, nullptr};
    for (;;) {
        int id = 0;
        if (!SDL_ShowMessageBox(&main_menu, &id) || id < 0) return Action::None;
        if (id != screen_size) return static_cast<Action>(id);
        if (!SDL_ShowMessageBox(&size_menu, &id)) return Action::None;
        if (id > 0) return static_cast<Action>(id);
    }
}

// Scale and center the game window within the usable display bounds, accounting for decorations.
void set_window_size(SDL_Window* window, int logical_width, int logical_height, Action size) {
    constexpr double scales[] = {0.5, 1.0, 2.0, 3.0, 4.0};
    const double nominal = scales[static_cast<int>(size) - static_cast<int>(Action::Tiny)];
    double scale = nominal;
    SDL_Rect usable{};
    const auto display = SDL_GetDisplayForWindow(window);
    const bool have_bounds = SDL_GetDisplayUsableBounds(display, &usable);
    int top = 0, left = 0, bottom = 0, right = 0;
    if (have_bounds) {
        SDL_GetWindowBordersSize(window, &top, &left, &bottom, &right);
        const double fit = std::min(
            static_cast<double>(usable.w - left - right) / logical_width,
            static_cast<double>(usable.h - top - bottom) / logical_height);
        if (fit <= 0.0) return;
        const double largest = std::min(4.0, fit);
        const double smallest = std::min(0.5, largest / 2.0);
        scale = smallest + (largest - smallest) * ((nominal - 0.5) / 3.5);
    }
    const int width = std::max(1, static_cast<int>(logical_width * scale));
    const int height = std::max(1, static_cast<int>(logical_height * scale));
    if (SDL_SetWindowSize(window, width, height) && have_bounds) {
        SDL_SetWindowPosition(window, usable.x + (usable.w - left - width - right) / 2 + left,
                              usable.y + (usable.h - top - height - bottom) / 2 + top);
    }
}
// Initialize the private runtime, provision the guest and firmware, then run the configured JNEXT session.
int run() {
    try {
        const char* base=SDL_GetBasePath();
        if(!base) throw std::runtime_error("Could not locate the GALDR application folder.");
        package_directory=fs::u8path(base);
        if(package_directory.filename().empty()) package_directory=package_directory.parent_path();
#ifdef __APPLE__
        // SDL's macOS base path is Contents/Resources, including when Gatekeeper
        // translocates the app. Only immutable resources belong in the bundle.
        char* preferences=SDL_GetPrefPath("GALDR", GALDR_DEMO ? "demo" : "full");
        if(!preferences) throw std::runtime_error(std::string("Could not locate GALDR's Application Support folder: ") + SDL_GetError());
        const std::string preference_path(preferences);
        SDL_free(preferences);
        state=fs::u8path(preference_path);
#else
        state=package_directory/"dat";
#endif
        firmware=state;
        try {
            fs::create_directories(state); fs::create_directories(firmware);
            for(const auto& folder:{state,firmware}) {
                auto probe=folder/".write-check";
                write(probe,{}); fs::remove(probe);
            }
        } catch(const std::exception& e) {
#ifdef __APPLE__
            throw std::runtime_error("GALDR could not write to its Application Support folder: " + state.u8string() + "\n" + e.what());
#else
            throw std::runtime_error("GALDR needs a writable folder. Reinstall GALDR using Setup in a folder you can write to.");
#endif
        }
        Lock lock(state/"running.lock");
        auto log_path = (state/"player.log").u8string();
        auto sink = Log::apply_sink_policy(log_sink_policy::decide(log_path.c_str(), nullptr));
        if (!sink.ok) throw std::runtime_error(sink.error);
        Log::init();
        Log::platform()->flush_on(spdlog::level::info);
        Log::platform()->info("Initializing SDL video");
        if (!SDL_Init(SDL_INIT_VIDEO))
            throw std::runtime_error(std::string("Could not initialize video: ") + SDL_GetError());
        auto game=prepare_game();
        load_boot();
        if(!setup_system(firmware/"system/next-system.img")) {
            SDL_Quit(); return 0;
        }
        if(!confirm_demo(nullptr)) { SDL_Quit(); return 0; }
#ifdef _WIN32
        SDL_SetEnvironmentVariable(SDL_GetEnvironment(),"JNEXT_CONFIG_DIR",firmware.u8string().c_str(),true);
#else
        setenv("JNEXT_CONFIG_DIR",firmware.u8string().c_str(),1);
#endif
        EmulatorConfig cfg;
        cfg.type=MachineType::ZXN_ISSUE2;
        cfg.load_file=game.u8string(); cfg.sd_card_image=(firmware/"system/next-system.img").u8string();
        // Keep the system image read-only while allowing guest saves through the private esxDOS root.
        cfg.sd_card_readonly=true; cfg.esxdos_stub=true; cfg.esxdos_stub_writable=true; cfg.esxdos_stub_root=game.parent_path().u8string(); cfg.turbo_sound=true;
        auto app=std::make_unique<SdlApp>(); app->set_config(cfg);
        if(!app->init(0,nullptr)) {app->shutdown();throw std::runtime_error("GALDR could not initialize the emulator with these files.");}
        Log::platform()->info("Emulator initialized; loading {}", cfg.load_file);
        app->set_pending_load(cfg.load_file,0);
        app->run(); int code=app->exit_code(); app->shutdown(); return code;
    } catch(const std::exception& e) {Log::platform()->error("{}", e.what());error(e.what());SDL_Quit();return 1;}
}
} // namespace galdr
