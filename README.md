# Skylanders Portal Emulator
by PondStalker

**For help with any questions, issues, or if you have any ideas, join https://discord.gg/TZqhupXxmF**

Put any Skylander into Skylanders Imaginators on a PS4 straight from your PC. Works with your real portal or no portal at all. Only works on PS4 with GoldHEN for now.

Only get it from github.com/PondStalker, the release page has fingerprints if you wanna check your download.

## What do I need?
- A jailbroken PS4 with GoldHEN
- Skylanders Imaginators **CUSA05158 version 01.00**. Other regions or versions won't work, the plugin just does nothing there
- A Windows 10 or 11 PC on the same network. Nothing else to install

## How do I set it up?
1. Turn on GoldHEN and its FTP server on the PS4, game closed
2. Copy `plugin/skylog.prx` to `/data/GoldHEN/plugins/` with any FTP program, like FileZilla
3. Add this at the end of `/data/GoldHEN/plugins.ini`, keep what's already in there

```
[CUSA05158]
/data/GoldHEN/plugins/skylog.prx
```

4. Make sure plugins are on in the GoldHEN settings
5. Unzip everything first, then open `Skylanders Portal.exe` and hit Find my PS4, or type in its IP (Settings > Network > View Connection Status) and port 2121. Keep the exe in the same folder as `parts` and `figures`
6. Start the game, once it says Portal is awake you're good

## Wanna use your real portal?
Plug it in and restart the game.

## Characters don't keep their progress?
No save = just testing, starts over every time. Hit Create save and after that they save by themselves.

## How do I mix Swappers?
Use Top and Bottom instead of the colored button.

## How do I make a custom?
Pick a blank crystal, make them in game then hit Create save. 1 crystal = 1 character.

## Can I play with my real figure and keep the progress?
Yep, needs the real portal. Copy my figure makes a save of it, take the real one off before you use the copy. Save to figure puts the progress back on it.

## Chest won't go on or it's empty?
The game only takes 1 at a time and once you open one it stays empty.

## Can I add my own dumps?
Throw them in `figures` (.dump or .bin) and reopen the app. That's the whole skylandersNFC pack minus customs other people made, traps and the Nintendo only ones are hidden in the app since they don't work in Imaginators on PS4. `figures/list.csv` lists everything if you wanna search it.

## Someone lost progress after a swap?
Wait a few secs before swapping someone so the game can save.

## Game crashes right after starting?
The next start waits longer by itself, after that it's back to normal.

## Nothing happens?
Check the game version, the plugins.ini lines and that plugins are on in GoldHEN.

## How do I remove it?
Take those 2 lines out of plugins.ini. Your saves stay on the PS4 in `/data/skylog` till you delete them.

## Don't trust the exe?
All the code is in `source` on the GitHub page. Run `source/app/skyportal.py` with Python, or build the exe yourself with `pip install pyinstaller pywebview` then `pyinstaller --windowed --add-data "ui;ui" skyportal.py`.

No game files in here, the figure files are from the skylandersNFC packs. Not made by or connected to Activision or Sony.
