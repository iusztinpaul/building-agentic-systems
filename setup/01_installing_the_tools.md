# Installing the tools

The base setup needs four tools:

| Tool | What it's for |
| --- | --- |
| [git](https://git-scm.com/) | Downloads the code |
| [GNU Make](https://www.gnu.org/software/make/) | Runs every command from the guides, as in `make local-start` |
| [uv](https://docs.astral.sh/uv/) | Installs Python 3.14 and the Python packages. You don't have to install Python yourself |
| [Docker](https://www.docker.com/) | Runs the database and the pipelines |

Follow the section of your operating system, then [check the tools](#check-the-tools).

## macOS

Install `git` and `make`, which come with Apple's command line tools. If they are already installed, it says so:

```bash
xcode-select --install
```

Install `uv`:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Install [Docker Desktop](https://docs.docker.com/desktop/setup/install/mac-install/), then open it and wait until it says it is running.

## Linux (Ubuntu or Debian)

Install `git`, `make`, and `curl`:

```bash
sudo apt update && sudo apt install -y git make curl
```

Install `uv`:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Install [Docker Engine](https://docs.docker.com/engine/install/), which includes Docker Compose:

```bash
curl -fsSL https://get.docker.com | sh
```

Allow your user to run Docker without `sudo`. Then, log out and back in:

```bash
sudo usermod -aG docker $USER
```

## Windows

The commands need a Linux terminal, which Windows provides through WSL2. We haven't tested the code on Windows, so [tell us](https://github.com/iusztinpaul/building-agentic-systems/discussions) if something doesn't work.

1. Open PowerShell as an administrator, install WSL2 with Ubuntu, and restart your computer:

    ```powershell
    wsl --install
    ```

2. Install [Docker Desktop](https://docs.docker.com/desktop/setup/install/windows-install/) and turn on its [WSL2 integration](https://docs.docker.com/desktop/features/wsl/) for Ubuntu.
3. Open the **Ubuntu** app and follow the [Linux](#linux-ubuntu-or-debian) section, without its Docker steps.

From here on, run every command in the Ubuntu terminal, and keep the code in your Linux home folder, not under `/mnt/c`.

## Check the tools

Open a new terminal, so it finds the tools you just installed. Each command must print a version:

```bash
git --version
```

```bash
make --version
```

```bash
uv --version
```

```bash
docker compose version
```

Check that Docker is running. It must print an empty table or a list of containers, not an error:

```bash
docker ps
```

## Next steps

Continue with the [Quickstart](README.md#quickstart).
