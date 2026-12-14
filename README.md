# Smart Organizer 🗂️⚡

A lightweight, zero-dependency Python desktop GUI utility that automatically sorts cluttered directories into clean categories—complete with a dry-run preview mode and full one-click undo support.

## ✨ Features
* **Zero External Dependencies:** Built 100% with Python's standard library (`tkinter`, `pathlib`, `shutil`, `json`)—runs immediately on any system with Python installed.
* **Dry-Run Preview Mode:** Inspect every planned file move in the live activity console before modifying your directory.
* **Collision-Safe Sorting:** Categorizes files into `Images`, `Documents`, `Videos`, `Audio`, `Archives`, `Installers`, `Code`, and `Others` without ever overwriting duplicate filenames.
* **One-Click Undo:** Logs every operation to a JSON manifest so you can revert any organization pass cleanly.

## 🚀 How to Run
1. Make sure Python 3.8+ is installed on your machine.
2. Download `organizer.py` from this repository.
3. Run the application:
   ```bash
   python organizer.py
