# Nakan Batch GIF

Turn a bunch of videos into high-quality GIFs at once, each with its own settings, using the gifski encoder. Windows and macOS.

![Nakan Batch GIF](assets/screenshot.png)

I love Gifski on the Mac, but it does one video at a time, and on Windows there's only a very basic version. When I need GIFs for a portfolio page or a handoff, it's usually ten clips, not one. So I made a small app around the same encoder: drop all the videos, set each one up, hit **Convert all**, and the GIFs come out next to the videos (or in a folder you pick) and already copied to the clipboard, ready to paste in Slack, Discord, WhatsApp or a folder. I hope it saves you some time too.

## Features

- **A queue of videos.** Drag and drop files or whole folders, or use **+ Add videos**.
- **Settings per video.** Size, frame rate, quality, speed, trim, loop and bounce. Select several videos (Ctrl/Cmd-click or Shift-click) to change them together; size keeps each video's own ratio.
- **Interactive trim.** Drag the start and end handles under the preview and the frame updates live while you hold the click.
- **File size estimate** for the current settings, in the panel and on each video in the list, so you know before converting.
- **Resizable layout.** Drag the divider between the list and the settings to make the preview bigger.
- **Convert all** in one click, one after the other, with progress for each.
- **Copy GIFs to the clipboard** as files when the batch finishes, or per video with **Copy**. Paste them in chat apps, browsers or Explorer/Finder.
- **Transparency is kept.** ProRes 4444, WebM with alpha, PNG-based movs… become GIFs with transparent pixels.
- Save next to each video or to one folder. Converting the same video again replaces its own GIF instead of piling up copies.
- gifski and ffmpeg come inside the app. Nothing to install.

## Download

Get the latest version from [Releases](../../releases/latest):

- **Windows:** `Nakan-Batch-GIF-Windows.exe`
- **Mac with Apple chip (M1 and newer):** `Nakan-Batch-GIF-macOS-AppleSilicon.dmg`
- **Mac with Intel:** `Nakan-Batch-GIF-macOS-Intel.dmg`

The app isn't signed with a paid Apple/Microsoft certificate, so the first time you open it:

- **Windows:** if SmartScreen shows "Windows protected your PC", click **More info → Run anyway**.
- **macOS:** drag the app to Applications and open it. If macOS says it can't verify the app, go to **System Settings → Privacy & Security**, scroll down and click **Open Anyway**. (Or run `xattr -cr "/Applications/Nakan Batch GIF.app"` in Terminal.)

## How to use

1. Drag your videos (or a folder) into the window, or click **+ Add videos**. On Windows you can also drop videos on the app's icon.
2. Click a video in the list to set it up on the right. Drag the divider between the list and the panel to make the preview bigger.
   - **Size:** type a width or height (the other follows when *Keep ratio* is on), or pick 25 / 50 / 75 / 100% of the original.
   - **Frame rate:** 15–25 fps is usually plenty for GIFs. Fewer frames = smaller file.
   - **Quality:** 90 is gifski's default. Lowering it makes smaller files with a bit more noise.
   - **Speed:** speeds up or slows down the clip.
   - **Trim:** drag the handles under the preview (the preview shows the in or out frame while you drag), or type start and end in seconds (`2.5`) or minutes (`1:05`). **Reset** uses the whole video again.
   - **Loop:** forever, once, twice or three times. **Bounce** plays it forwards and then backwards.
3. To set several videos at once, select them with Ctrl/Cmd-click or Shift-click, or use **Select all**. **Use these settings on all videos** copies the current settings to the whole list, and **Make these the default for new videos** saves them for next time.
4. Choose where to save at the bottom: **Next to each video** or **In this folder**.
5. Leave **Copy GIFs to clipboard when done** on if you want to paste them right away.
6. Click **Convert all**. When it's done, use **Copy** or **Show** on each video, or **Copy all GIFs**. Double-click a finished video to open its GIF.

Changing a setting on a video that's already converted marks it to convert again on the next **Convert all**. **Remove finished** clears the done ones from the list. The Delete key removes the selected videos.

GIF is an old and heavy format, so long or large clips make big files. The size estimate (≈ MB) updates a moment after each change: it encodes a short sample with your settings and scales it up, so it's close but not exact.

## Building from source

```
pip install --only-binary=:all: imageio-ffmpeg
pip install -r requirements-build.txt
python build.py
```

`build.py` downloads gifski from its official release and puts it with ffmpeg in `bin/`, then builds with PyInstaller. Pushing to `main` builds Windows and macOS versions on GitHub Actions, converts two test clips with the real gifski, and attaches the apps to a Release named after the VERSION in the code.

## Credits

Built on [gifski](https://gif.ski) by Kornel Lesiński, [FFmpeg](https://ffmpeg.org) (via [imageio-ffmpeg](https://github.com/imageio/imageio-ffmpeg)), [CustomTkinter](https://github.com/TomSchimansky/CustomTkinter) and [tkinterdnd2](https://github.com/Eliav2/tkinterdnd2). The Mac Gifski app by Sindre Sorhus was the inspiration. See [NOTICE.md](NOTICE.md).
