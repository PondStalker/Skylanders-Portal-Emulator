# Skylanders Portal Emulator
by PondStalker

**For help with any questions, issues, or if you have any ideas, join https://discord.gg/TZqhupXxmF**

**Make sure you only get it from [this link](https://github.com/PondStalker/Skylanders-Portal-Emulator), anywhere else could be fake and/or a copy.**

Put any Skylander into Skylanders Imaginators on a PS4 straight from your PC. Works with your real portal or no portal at all. Only works on PS4 with GoldHEN for now.

## What do I need?
- A jailbroken PS4 with GoldHEN
- Skylanders Imaginators **CUSA05158 (EUR) version 01.00**, other regions or versions won't work
- A Windows 10 or 11 PC on the same network

## How do I set it up?
1. Download the zip from [Releases](https://github.com/PondStalker/Skylanders-Portal-Emulator/releases/latest) and unzip everything, keep it all in the same folder
2. Turn on GoldHEN and its FTP server on the PS4, game closed
3. Copy `plugin/skylog.prx` to `/data/GoldHEN/plugins/` with any FTP program, like FileZilla
4. Add this at the end of `/data/GoldHEN/plugins.ini`, keep what's already in there
   ```
   [CUSA05158]
   /data/GoldHEN/plugins/skylog.prx
   ```
5. Make sure plugins are on in the GoldHEN settings
6. Open `Skylanders Portal.exe` and hit Find my PS4, or type in its IP (Settings > Network > View Connection Status) and port 2121
7. Start the game, once it says Portal is awake you're good

## Something not working?
- **Nothing happens:** Check the game version, the plugins.ini lines and that plugins are on in GoldHEN.
- **Game crashes right after starting:** The next start waits longer by itself, after that it's back to normal.

## Good to know
- **Progress:** No save = just testing, starts over every time. Hit Create save and after that they save by themselves.
- **Swapping:** Wait a few secs before swapping someone so the game can save.
- **Swappers:** Use Top and Bottom instead of the colored button to mix them.
- **Customs:** Pick a blank crystal, make them in game then hit Create save. 1 crystal = 1 character.
- **Chests:** The game only takes 1 at a time and once you open one it stays empty.
- **Real portal:** Plug it in and restart the game.
- **Real figures:** Needs the real portal. Copy my figure makes a save of it, take the real one off before you use the copy. Save to figure puts the progress back on it.
- **Your own dumps:** Throw them in `figures` (.dump or .bin) and reopen the app.

## How do I remove it?
Take those 2 lines out of plugins.ini. Your saves stay on the PS4 in `/data/skylog` till you delete them.

---
All the code is in `source` on the GitHub page. No game files in here, the figure files are from the skylandersNFC packs. Not made by or connected to Activision or Sony.
