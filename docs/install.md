# Install ForgeMind · 安装 ForgeMind

Use Python 3.10+ with SQLite, pip and venv. The runtime uses only the standard
library. These commands use Bash. Choose **one** installation method. GitHub
installs require Git and network access. Building from source normally downloads
build tools. For disconnected machines, transfer a wheel and use the offline steps.

请使用带 SQLite、pip 和 venv 的 Python 3.10 或更高版本。运行时仅需标准库。下列命令使用 Bash，安装方式任选一种。从 GitHub 安装需要 Git 和网络，从源码构建通常也要下载构建工具。离线机器可直接使用预先下载的 wheel。

## GitHub

Create a virtual environment and install the repository's default branch.
To select a published tag, append `@v0.2.0` to the Git URL once the tag exists.

创建并激活虚拟环境，再安装仓库默认分支。发布标签后，可在 Git 地址末尾添加 `@v0.2.0` 来指定版本。

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install git+https://github.com/aswwabop/forgemind.git
```

## From a clone · 从本地仓库安装

Skip the first two commands if you are already at the repository root.

如果已经在仓库根目录，请跳过前两条命令。

```bash
git clone https://github.com/aswwabop/forgemind.git
cd forgemind
python3 -m venv .venv
source .venv/bin/activate
pip install .
```

## pipx

For CLI use, pipx manages the environment. With pipx installed, run the
following outside a virtual environment. If the command is missing from
`PATH`, run `pipx ensurepath` and reopen your shell. In a clone you can use
`pipx install .` instead.

只需要命令行时，可让 pipx 管理环境。安装 pipx 后，请在虚拟环境外运行下列命令。如果找不到命令，请执行 `pipx ensurepath` 并重新打开终端。也可以在仓库根目录运行 `pipx install .`。

```bash
pipx install git+https://github.com/aswwabop/forgemind.git
```

## Verify offline · 离线验证

Run these commands from any directory. For this release expect `forgemind 0.2.0`
and JSON with `"expert": "architect"` and `"status": "completed"`. The mock
workflow runs without a key. The database disappears when the command exits.

安装后可在任意目录执行。此版本应输出 `forgemind 0.2.0`，演示结果的 JSON 应包含 `"expert": "architect"` 和 `"status": "completed"`。模拟流程无需密钥，进程退出后内存数据库随即释放。

```bash
forgemind --version
forgemind --help
forgemind serve --help
forgemind --db :memory: "design a cache layer"
```

## Local console · 本机控制台

Use a fresh directory. The first command creates a demo database. Save the
printed task ID. At the hidden prompt enter a private, temporary operator token
of 1–1024 printable ASCII characters without spaces. Keep it out of files, URLs
and command arguments. Leave the server running on `127.0.0.1:8765` while
you check the saved task. Stop with Ctrl+C.

请在新目录中运行。第一条命令会创建演示数据库，请记下输出的任务 ID。在隐藏输入提示下输入临时操作令牌，长度为 1 至 1024 个可打印 ASCII 字符，不含空格。请勿将令牌写入文件、URL 或命令参数。查询任务期间请保持服务在 `127.0.0.1:8765` 上运行。按 Ctrl+C 停止。

```bash
forgemind --db demo.db "design a cache layer"
read -rs -p 'Operator token: ' FORGEMIND_OPERATOR_TOKEN && echo
export FORGEMIND_OPERATOR_TOKEN
forgemind serve --db demo.db
unset FORGEMIND_OPERATOR_TOKEN
```

In a second terminal, activate the same pip environment and use the same
token. Enter just the task ID when asked. The [SDK](sdk.md) should print
`completed`.

在第二个终端激活相同的 pip 虚拟环境，输入同一令牌，再按提示输入任务 ID。[SDK](sdk.md) 应输出 `completed`。

```bash
read -rs -p 'Operator token: ' FORGEMIND_OPERATOR_TOKEN && echo
export FORGEMIND_OPERATOR_TOKEN
python -c 'from forgemind.client import Client; print(Client().get_task(input("Task ID: ")).status)'
unset FORGEMIND_OPERATOR_TOKEN
```

## Docker

Build at the clone root. The build needs the Python base image and build tools.
The default command runs one in-memory task as UID 10001 and exits. You can
replace the command with any CLI arguments.

请在仓库根目录构建，构建时需要 Python 基础镜像和构建工具。镜像默认以 UID 10001 在内存中执行一项任务后退出，也可自行指定命令行参数。

```bash
docker build -t forgemind:0.2.0 .
docker run --rm --network none forgemind:0.2.0
docker run --rm --network none forgemind:0.2.0 --help
```

### Compose on Linux · Linux 上的 Compose

With the image built, run the following on a trusted Linux Docker host. Compose
first writes a sample task to a named volume, then starts the read-only console.
Use the task ID from the demo log and the token you entered. The console shares
the host network so local clients can reach `127.0.0.1:8765`. A published bridge
port cannot reach the container's private loopback. Docker administrators can
inspect container environment variables. Use the native CLI when host networking
is unavailable or unsuitable.

完成镜像构建后，在可信的 Linux Docker 主机上运行以下命令。Compose 先将演示任务写入命名卷，再启动只读控制台。使用演示日志中的任务 ID 和刚才输入的令牌。控制台与宿主机共享网络，本机客户端可访问 `127.0.0.1:8765`。桥接网络的端口映射无法连接容器内部的回环地址。Docker 管理员可以查看容器环境变量。如不便共享宿主网络，请使用本机命令行。

```bash
read -rs -p 'Operator token: ' FORGEMIND_OPERATOR_TOKEN && echo
export FORGEMIND_OPERATOR_TOKEN
docker compose up --wait console
docker compose logs demo
docker compose exec console python -c 'from forgemind.client import Client; print(Client().get_task(input("Task ID: ")).status)'
unset FORGEMIND_OPERATOR_TOKEN
```

Enter the ID from the demo log when prompted. The health check expects HTTP 401
for a request without a token on the default port. Run `docker compose down` to stop. The
volume persists so SQLite can keep its database and WAL files together.

看到提示后，请输入演示日志中的任务 ID。健康检查会向默认端口发送不含令牌的请求，预期返回 HTTP 401。使用 `docker compose down` 停止。命名卷会保留数据库和 SQLite 的 WAL 文件。

## Offline packages · 离线发行包

If you already have the release wheel, put it in `dist/` and skip the build.
To build offline from the clone, use an interpreter that already has
`setuptools>=61` and `wheel`. The following calls the configured backend directly
and produces both `.tar.gz` and `.whl` in `dist/`. Start from a clean checkout.

如已有发行版 wheel，将它放入 `dist/` 并跳过构建。离线构建时请使用干净的仓库副本，确保当前 Python 已安装 `setuptools>=61` 和 `wheel`。以下命令直接调用构建后端，在 `dist/` 下生成 `.tar.gz` 源码包与 `.whl` 安装包。

```bash
python3 - <<'PY'
from setuptools.build_meta import build_sdist, build_wheel
build_sdist("dist")
build_wheel("dist")
PY
```

Install the wheel into a fresh temporary environment without contacting an index.

使用全新的临时虚拟环境安装 wheel，整个过程无需访问包索引。

```bash
work=$(mktemp -d)
python3 -m venv "$work/venv"
source "$work/venv/bin/activate"
python -m pip install --no-index dist/forgemind-0.2.0-py3-none-any.whl
python -m pip check
forgemind --help
forgemind --db :memory: "design a cache layer"
```

From the clone, run `python -I scripts/check_install.py --tag v0.2.0` for
additional checks on the installed package. Use `deactivate` when finished.
See the [release notes](releases/v0.2.0.md) for upgrade guidance.

在仓库根目录还可运行 `python -I scripts/check_install.py --tag v0.2.0` 进一步检查安装结果。完成后使用 `deactivate` 退出环境。升级前请阅读[发行说明](releases/v0.2.0.md)。
