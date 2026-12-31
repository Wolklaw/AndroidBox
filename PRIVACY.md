# Androidbox privacy policy

Last updated: 30 December 2026

Androidbox is an open-source program by Wolklaw that runs Google's Android Emulator on your PC and can show a phone you connect to it. It has no Androidbox account, no ads, no analytics and no telemetry. Wolklaw runs no server that receives data from the app, so Wolklaw does not collect, sell or share your personal information.

The app does store personal data on your PC and does connect to the internet. This page lists both.

## What is stored on your PC

Everything is kept in `%LOCALAPPDATA%\Androidbox` on Windows and `~/.local/share/Androidbox` on Linux, or in the folders you choose instead.

- **Android instances.** Each instance is a whole Android system. It holds whatever you put in it, including Google accounts, app data, messages, files and saved states.
- **Settings and profiles.** Your preferences, controls, macros, per-game settings, and any proxy address, proxy username and password, or phone number you enter. A proxy password is stored as plain text.
- **Logs.** The emulator's and Androidbox's logs, used to explain problems.
- **Play notes.** Only if you turn on game list drafts: how long each game was open and whether it crashed. It is off by default.

Screenshots, recordings and backups are saved as files on your PC. A backup contains the whole instance, including its accounts and app data, and is **not encrypted**. Keep it somewhere safe.

## What Androidbox connects to

| Service | When | What it can see |
| --- | --- | --- |
| Google (`dl.google.com`) | Downloading the emulator and Android images | Your IP address and the file requested |
| Download mirrors you add | If Google's server fails | The same |
| GitHub | Update checks, update downloads, the shared game list (once a day), phone mirroring's scrcpy server (first use) | Your IP address and the file requested |
| AdGuard DNS (`dns.adguard-dns.com`) | While an instance's ad blocking is on. **It is on by default** | The domain names Android looks up, and your IP address |
| Mozilla | Only if you ask Androidbox to install Firefox | Your IP address and the file requested |
| Your proxy | Only if you set one | The instance's traffic that goes through it |

Update checks, automatic updates and the shared game list can be turned off in Androidbox's settings. Ad blocking can be turned off in each instance's settings. These requests carry no account or identifier from Androidbox.

Android itself, Google Play services and the apps you install send data under their own policies, not this one. See [Google's privacy policy](https://policies.google.com/privacy), [GitHub's](https://docs.github.com/en/site-policy/privacy-policies/github-general-privacy-statement), [AdGuard DNS's](https://adguard-dns.io/en/privacy.html) and [Mozilla's](https://www.mozilla.org/privacy/).

Androidbox starts Google's emulator with its usage metrics turned off. The older emulator used for Android 4.1 does not have that option.

## Features that share data between devices

- **Clipboard.** Text you copy is shared between your PC and the running Android instance.
- **Location, camera and phone number.** Android receives only the location and phone number you enter. Your webcam reaches Android only if you turn the camera on; it is off by default.
- **Android notifications on your PC.** Off unless you turn it on. A small helper app inside Android passes notification titles and text to your PC. They also appear in Android's log, so they can be part of a diagnostics file you save.
- **Your own phone.** If you connect a phone, its screen, sound, input and clipboard pass between the phone and your PC over USB or your network. Nothing is sent to Wolklaw.
- **Remote play.** Off by default. When on, your PC serves the instance's screen to a browser that has the secret link. The connection is plain HTTP and **is not encrypted by Androidbox**, so use it only on a network you trust or through an encrypted one such as Tailscale.
- **Claude Code control.** Off by default. When on, Claude Code on your PC can see and control running instances. What it reads is handled under [Anthropic's privacy policy](https://www.anthropic.com/legal/privacy).

## What you send yourself

Bug reports, diagnostics files and game list entries leave your PC only when you send them. GitHub issues and pull requests are public, and diagnostics files contain Android's logs, so read them before attaching them.

## Deleting your data

- Delete an instance or a profile in Androidbox to remove its data.
- When you uninstall on Windows, choose **Yes** when asked to also delete your Android images, instances and profiles. Choosing No, or uninstalling silently, keeps them.
- To remove what is left, delete the Androidbox folder listed above and any folder you moved instances to.
- Delete screenshots, recordings and backups you saved elsewhere yourself.

Deleting an instance does not delete data held by Google or by the apps you used. Manage that with those services.

## Children

Androidbox is not directed at children and collects no information from anyone.

## Changes and contact

Changes to this policy are published on this page, and its history is visible on GitHub. Questions: [open an issue](https://github.com/Wolklaw/Androidbox/issues) or write to hello@wolklaw.dev.
