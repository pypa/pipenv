[English](./README.md) | 简体中文

<a id="pipenv-python-development-workflow-for-humans"></a>
Pipenv：面向人类的 Python 开发工作流
==============================================

[![image](https://img.shields.io/pypi/v/pipenv.svg)](https://python.org/pypi/pipenv)
[![image](https://img.shields.io/pypi/l/pipenv.svg)](https://python.org/pypi/pipenv)
[![CI](https://github.com/pypa/pipenv/actions/workflows/ci.yaml/badge.svg)](https://github.com/pypa/pipenv/actions/workflows/ci.yaml)
[![image](https://img.shields.io/pypi/pyversions/pipenv.svg)](https://python.org/pypi/pipenv)

------------------------------------------------------------------------

**Pipenv** 是一个 Python virtualenv 管理工具，支持多种系统，很好地弥合了 pip、python（使用系统 Python、pyenv 或 asdf）与 virtualenv 之间的鸿沟。
*Linux、macOS 和 Windows 在 pipenv 中都是一等公民。*

Pipenv 会自动为你的项目创建并管理 virtualenv，并在你安装/卸载包时从 `Pipfile` 中添加/移除包。它还会生成项目的 `Pipfile.lock`，用于构建可复现的确定性结果。

Pipenv 主要面向应用的用户与开发者，提供一种简单的方式来获得一致的项目工作环境。

Pipenv 试图解决的问题是多方面的：

- 你不再需要分别使用 `pip` 和 `virtualenv`：它们协同工作。
- 维护带有包哈希值的 `requirements.txt` 文件可能很麻烦。Pipenv 使用 `Pipfile` 和 `Pipfile.lock` 将抽象的依赖声明与最后一次经过测试的依赖组合分离开来。
- 哈希值记录在锁文件中，并在安装时校验，始终把安全放在首位。
- 强烈鼓励使用最新版本的依赖，以尽量减少[因使用过时组件带来的安全风险](https://www.owasp.org/index.php/Top_10-2017_A9-Using_Components_with_Known_Vulnerabilities)。
- 让你洞察自己的依赖图（例如 `$ pipenv graph`）。
- 通过支持使用 `.env` 文件进行本地定制，简化开发工作流。

目录
------------------

- [Pipenv：面向人类的 Python 开发工作流](#pipenv-python-development-workflow-for-humans)

- [安装](#installation)

- [功能特性](#features)

- [基本概念](#basic-concepts)

- [其他命令](#other-commands)

- [Shell 补全](#shell-completion)

- [用法](#usage)

    - [用法示例](#usage-examples)

    - [命令](#commands)

    - [定位项目](#locate-the-project)

    - [定位 virtualenv](#locate-the-virtualenv)

    - [定位 Python 解释器](#locate-the-python-interpreter)

    - [安装包](#install-packages)

    - [从 git 安装](#installing-from-git)

    - [安装开发依赖](#install-a-dev-dependency)

    - [查看依赖图](#show-a-dependency-graph)

    - [生成锁文件](#generate-a-lockfile)

    - [安装所有开发依赖](#install-all-dev-dependencies)

    - [卸载全部内容](#uninstall-everything)

    - [使用 shell](#use-the-shell)

- [文档](#documentation)

<a id="installation"></a>
安装
------------

**Pipenv 可通过 Python 3.11 及以上版本安装，包括 Python 3.15。**

对大多数用户，我们推荐使用 `pip` 安装 Pipenv：

    pip install --user pipenv

或者，如果你使用 FreeBSD：

    pkg install py39-pipenv

或者，如果你使用 Gentoo：

    sudo emerge pipenv

或者，如果你使用 Void Linux：

    sudo xbps-install -S python3-pipenv

另外，有些用户更喜欢使用 [Pipx](https://pypi.org/p/pipx)：

    pipx install pipenv

或者，有些用户更喜欢使用 Python 的 pip 模块：

    python -m pip install pipenv

最新安装说明请参阅[文档](https://pipenv.pypa.io/en/latest/#install-pipenv-today)。

✨🍰✨

<a id="features"></a>
功能特性
----------

-   在轻松做到*只指定你想要的内容*的同时，实现真正的*确定性构建*。
-   为锁定的依赖生成并校验文件哈希值。
-   如果 `pyenv` 或 `asdf` 可用，会自动安装所需的 Python 版本。
-   通过递归查找 `Pipfile`，自动定位项目根目录。
-   如果项目还没有 `Pipfile`，会自动生成。
-   在标准位置自动创建 virtualenv。
-   安装/卸载包时自动向 `Pipfile` 添加/移除包。
-   如果存在 `.env` 文件，会自动加载。

命令参考请参阅[命令文档](https://pipenv.pypa.io/en/latest/commands.html)。

<a id="basic-concepts"></a>
### 基本概念

-   如果尚不存在 virtualenv，会自动创建一个。
-   调用 `install` 时若不传参数，将安装 `[packages]` 中指定的所有包。
-   否则，将采用 virtualenv 的默认设置。


<a id="shell-completion"></a>
### Shell 补全

Shell 补全部件由 [argcomplete](https://kislyuk.github.io/argcomplete/) 提供。
请先安装可选依赖：

    pip install "pipenv[completion]"

对于 **fish**，将以下内容加入 `~/.config/fish/completions/pipenv.fish`：

    register-python-argcomplete --shell fish pipenv | source

还有一个 [fish 插件](https://github.com/fisherman/pipenv)，可以自动为子 shell 启用补全！

对于 **zsh**，将以下内容加入 `~/.zshrc`：

    autoload -U bashcompinit
    bashcompinit
    eval "$(register-python-argcomplete pipenv)"

对于 **bash**（包括 Windows 上的 Git Bash），将以下内容加入 `~/.bashrc` 或 `~/.bash_profile`：

    eval "$(register-python-argcomplete pipenv)"

然后重新加载 Shell，Tab 补全即已启用！

> **注意：** 如果你从 pipenv < 2026.5.0 升级，旧的
> `_PIPENV_COMPLETE` 环境变量方式已不再有效。
> 请改用上面的 `register-python-argcomplete` 命令。
> 详情请参阅 [Shell 补全文档](https://pipenv.pypa.io/en/latest/shell.html#shell-completion)。

<a id="usage"></a>
用法
-------

    $ pipenv --help
    Usage: pipenv [OPTIONS] COMMAND [ARGS]...

    Options:
      --where                         Output project home information.
      --venv                          Output virtualenv information.
      --py                            Output Python interpreter information.
      --envs                          Output Environment Variable options.
      --rm                            Remove the virtualenv.
      --bare                          Minimal output.
      --man                           Display manpage.
      --support                       Output diagnostic information for use in
                                      GitHub issues.
      --site-packages / --no-site-packages
                                      Enable site-packages for the virtualenv.
                                      [env var: PIPENV_SITE_PACKAGES]
      --python TEXT                   Specify which version of Python virtualenv
                                      should use.
      --clear                         Clears caches (pipenv, pip).  [env var:
                                      PIPENV_CLEAR]
      -q, --quiet                     Quiet mode.
      -v, --verbose                   Verbose mode.
      --pypi-mirror TEXT              Specify a PyPI mirror.
      --version                       Show the version and exit.
      -h, --help                      Show this message and exit.


<a id="usage-examples"></a>
   ### 用法示例：

      使用 Python 3.7 创建新项目：
      $ pipenv --python 3.7

      删除项目 virtualenv（从当前目录推断）：
      $ pipenv --rm

      安装项目的所有依赖（包括开发依赖）：
      $ pipenv install --dev

      创建包含预发布版本的锁文件：
      $ pipenv lock --pre

      显示已安装依赖的关系图：
      $ pipenv graph

      检查已安装依赖是否存在安全漏洞：
      $ pipenv check

      将本地 setup.py 以可编辑方式安装到 virtualenv/Pipfile 中：
      $ pipenv install -e .

      使用更底层的 pip 命令：
      $ pipenv run pip freeze

<a id="other-commands"></a>
<a id="commands"></a>
   ### 命令：

      check         检查 PyUp Safety 安全漏洞以及 Pipfile 中提供的 PEP 508 标记。
      clean         卸载 Pipfile.lock 中未指定的所有包。
      graph         显示当前已安装依赖的关系图信息。
      install       安装指定的包并添加到 Pipfile；若未指定包，则安装 Pipfile 中的所有包。
      lock          生成 Pipfile.lock。
      open          在编辑器中查看指定模块。
      requirements  从 Pipfile.lock 生成 requirements.txt。
      run           执行安装在 virtualenv 中的命令。
      scripts       列出当前环境配置中的脚本。
      shell         在 virtualenv 中启动一个 shell。
      sync          安装 Pipfile.lock 中指定的所有包。
      uninstall     卸载指定的包并从 Pipfile 中移除。
      update        先运行 lock，再运行 sync。
      upgrade       更新指定依赖/子依赖的锁文件条目，但不实际安装包。
      verify        验证 Pipfile.lock 中的哈希值是否为最新。


<a id="locate-the-project"></a>
### 定位项目：

    $ pipenv --where
    /Users/kennethreitz/Library/Mobile Documents/com~apple~CloudDocs/repos/kr/pipenv/test

<a id="locate-the-virtualenv"></a>
### 定位 virtualenv：

    $ pipenv --venv
    /Users/kennethreitz/.local/share/virtualenvs/test-Skyy4vre

<a id="locate-the-python-interpreter"></a>
### 定位 Python 解释器：

    $ pipenv --py
    /Users/kennethreitz/.local/share/virtualenvs/test-Skyy4vre/bin/python

<a id="install-packages"></a>
### 安装包：

    $ pipenv install
    Creating a virtualenv for this project...
    ...
    No package provided, installing all dependencies.
    Virtualenv location: /Users/kennethreitz/.local/share/virtualenvs/test-EJkjoYts
    Installing dependencies from Pipfile.lock...
    ...

    To activate this project's virtualenv, run the following:
    $ pipenv shell

<a id="installing-from-git"></a>
### 从 git 安装：

你可以使用 pipenv 通过符合以下规则的 URL 格式，从 git 及其他版本控制系统安装包：

    <vcs_type>+<scheme>://<location>/<user_or_organization>/<repository>@<branch_or_tag>#<package_name>

唯一可选的部分是 `@<branch_or_tag>`。通过 SSH 使用 git 时，可以使用简写的 vcs 与 scheme 别名 `git+git@<location>:<user_or_organization>/<repository>@<branch_or_tag>#<package_name>`。注意解析时它会被转换为 `git+ssh://git@<location>`。

`<vcs_type>` 的有效值包括 `git`、`bzr`、`svn` 和 `hg`。`<scheme>` 的有效值包括 `http,`、`https`、`ssh` 和 `file`。在特定情况下还可以使用其他方案：`svn` 可与 `svn` 方案组合，`bzr` 可与 `sftp` 和 `lp` 组合。

请注意，**强烈建议**使用 `pipenv install -e` 以可编辑模式安装任何受版本控制的依赖，这样可以确保每次执行依赖解析时都使用仓库的最新副本，并包含所有已知依赖。

下面是一个示例，从标签 `v2.19.1` 安装位于 `https://github.com/requests/requests.git` 的 git 仓库，包名指定为 `requests`：

    $ pipenv install -e git+https://github.com/requests/requests.git@v2.19#egg=requests
    Creating a Pipfile for this project...
    Installing -e git+https://github.com/requests/requests.git@v2.19.1#egg=requests...
    [...snipped...]
    Adding -e git+https://github.com/requests/requests.git@v2.19.1#egg=requests to Pipfile's [packages]...
    [...]

你可以阅读更多关于 [pip 对 vcs 支持的实现](https://pip.pypa.io/en/stable/topics/vcs-support/)。

<a id="install-a-dev-dependency"></a>
### 安装开发依赖：

    $ pipenv install pytest --dev
    Installing pytest...
    ...
    Adding pytest to Pipfile's [dev-packages]...

<a id="show-a-dependency-graph"></a>
### 查看依赖图：

    $ pipenv graph
    requests==2.18.4
      - certifi [required: >=2017.4.17, installed: 2017.7.27.1]
      - chardet [required: >=3.0.2,<3.1.0, installed: 3.0.4]
      - idna [required: >=2.5,<2.7, installed: 2.6]
      - urllib3 [required: <1.23,>=1.21.1, installed: 1.22]

<a id="generate-a-lockfile"></a>
### 生成锁文件：

    $ pipenv lock
    Assuring all dependencies from Pipfile are installed...
    Locking [dev-packages] dependencies...
    Locking [packages] dependencies...
    Note: your project now has only default [packages] installed.
    To install [dev-packages], run: $ pipenv install --dev

<a id="install-all-dev-dependencies"></a>
### 安装所有开发依赖：

    $ pipenv install --dev
    Pipfile found at /Users/kennethreitz/repos/kr/pip2/test/Pipfile. Considering this to be the project home.
    Pipfile.lock out of date, updating...
    Assuring all dependencies from Pipfile are installed...
    Locking [dev-packages] dependencies...
    Locking [packages] dependencies...

<a id="uninstall-everything"></a>
### 卸载全部内容：

    $ pipenv uninstall --all
    No package provided, un-installing all dependencies.
    Found 25 installed package(s), purging...
    ...
    Environment now purged and fresh!

<a id="use-the-shell"></a>
### 使用 shell：

    $ pipenv shell
    Loading .env environment variables...
    Launching subshell in virtual environment. Type 'exit' or 'Ctrl+D' to return.
    $ ▯


### PIPENV 的用途与优势

要理解 Pipenv 解决的问题，先回顾一下 Python 包管理的演进会很有帮助。

回到最初的 Python 时代。那时有 Python，却没有干净的包安装方式。

随后出现了 Easy Install，它能相对轻松地安装其他 Python 包。但它有个问题：卸载不再需要的包并不容易。

接着是大多数 Python 用户熟悉的 pip。pip 让我们可以安装和卸载包，可以指定版本、执行 `pip freeze > requirements.txt` 将已安装的包列表输出到文本文件，再用这个文件通过 `pip install -r requirements.txt` 安装应用所需的全部内容。

但 pip 并没有提供将各个包相互隔离的能力。我们可能同时开发使用同一库不同版本的应用，因此需要一种方式来实现这种隔离。


Pipenv 旨在解决若干问题。
首先是：安装需要 pip，创建虚拟环境需要一个库，管理虚拟环境又需要一个库，再加上与这些库相关的所有命令，太多了。Pipenv 将包管理与虚拟环境支持集于一身，你可以只用一个工具来安装、卸载、追踪和记录依赖，并创建、使用与整理虚拟环境。用它启动项目时，如果你还没有使用虚拟环境，Pipenv 会自动为项目创建一个。

Pipenv 通过放弃 `requirements.txt` 惯例、改用名为 `Pipfile` 的新文档来实现依赖管理。当你用 Pipenv 安装库时，项目的 `Pipfile` 会自动更新，记录该次安装的详细信息，包括版本信息，以及可能的 Git 仓库位置、文件路径等。

其次，Pipenv 希望让复杂的相互依赖关系更易于管理。

使用 Pipenv 提供的 `Pipfile`，可以替你管理不同环境的依赖，从而避开这些问题。下面这条命令会安装项目的主要依赖：

 pipenv install

加上 `--dev` 参数会安装开发/测试依赖：

 pipenv install --dev
要生成 `Pipfile.lock` 文件，请运行：

pipenv lock

你也可以通过 Pipenv 运行 Python 脚本。要运行名为 `hello.py` 的顶层 Python 脚本，执行：

pipenv run python hello.py

然后你会在控制台看到预期的结果。

要启动一个 shell，请运行：

pipenv shell

如果你想把当前使用 `requirements.txt` 的项目迁移到 Pipenv，安装 Pipenv 后运行：

pipenv install -r requirements.txt

这会创建一个 `Pipfile` 并安装指定的依赖。


<a id="documentation"></a>
文档
---------------

文档位于 [pipenv.pypa.io](https://pipenv.pypa.io/en/latest/)。

<a id="star-history"></a>
## Star 历史

<a href="https://star-history.com/#pypa/pipenv&Date">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/svg?repos=pypa/pipenv&type=Date&theme=dark" />
    <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/svg?repos=pypa/pipenv&type=Date" />
    <img alt="Star History Chart" src="https://api.star-history.com/svg?repos=pypa/pipenv&type=Date" />
  </picture>
</a>
