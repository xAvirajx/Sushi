---
name: desktop-ops-automator
description: Physical Windows 11 GUI macro operator for WhatsApp Desktop calls/messages, Spotify playback, and Explorer file workflows
version: 1.0.0
author: Project Sushi
tags: [windows, gui, whatsapp, spotify, explorer]
tools: [Bash, Screenshot, WhatsApp]
---
# Desktop Operations & GUI Macro Skill

When invoked for desktop application control:
1. Enforce Win32 foreground window elevation (`_force_hwnd_foreground`) before sending keystrokes or clicks.
2. Verify visual window state and capture anti-mirror screenshots for HUD telemetry.
