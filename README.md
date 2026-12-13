# PatchVis

PatchVis is a browser-based viewer and patch coordinate editor for whole-slide pathology images. View slides in place on your computer or a connected server, edit patch coordinates, and export PathoDynamics-compatible H5 files.

Use **切换来源** to choose where your data lives. Click **打开文件** to select one WSI and optional H5 files, or **打开工作区** to select a folder. PatchVis remembers the folder and reads its `patchvis.json` batch manifest when present.

On a local Windows service with the system picker enabled, each button opens the corresponding system dialog immediately. For files in different folders, use the **跨目录** arrow beside **打开文件**. On servers and other services without a system picker, browse the available folders by clicking their names.

[Installation and usage](docs/user-guide.md)
