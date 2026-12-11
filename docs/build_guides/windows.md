# Build AYON launcher on Windows

## Requirements
---

To build AYON you will need some tools and libraries. We do not provide any of these tools. You have to install them yourself.
- **PowerShell** 5.0+ [GitHub repository](https://github.com/PowerShell/PowerShell)
- [**git**](https://git-scm.com/downloads)
- [**Rust**](https://rust-lang.org/tools/install/)
- [**uv**](https://docs.astral.sh/uv/)
- [**Python 3.11**](https://www.python.org/downloads/)
- [**Inno Setup**](https://jrsoftware.org/isdl.php) for installer

### More tools **might** be needed for installing python dependencies
- [**CMake**](https://cmake.org/)
- [**Visual Studio**](https://visualstudio.microsoft.com/cs/downloads/)

## Build

Open PowerShell and change directory where you want to clone repository.
#### Clone repository
```sh
git clone --recurse-submodules git@github.com:ynput/ayon-launcher.git
```

#### Prepare environment
Create virtual environment in `./.venv` and install python runtime dependencies like PySide, Pillow..
```
./tools/manage.ps1 create-env
./tools/manage.ps1 install-runtime-dependencies
```

#### Build AYON Desktop
Build AYON executables in `./build/output/`.
```
./tools/manage.ps1 build
```

#### Create installer
Create installer that can be distributed to server and workstations.
```
./tools/manage.ps1 make-installer
```

Output files are in `./build/installer/` directory. You should find `.exe` and `.json` file. JSON file contains metadata required for server.

Installer filename of `x86_64` build is `AYON-{version}-win-setup.exe`. Build for other CPU architecture has the architecture in the filename, e.g. `AYON-{version}-win-arm64-setup.exe`.
