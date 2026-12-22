# lan-share

局域网「文件 / 文字投放箱」。

服务端跑在一台常开机器上（本项目部署在一台 WSL2 上，监听 `0.0.0.0:8090`）；
Windows 和 Android 两个客户端都能**上传、查看（最新在前）、下载、删除、全选批量删除**。

没有网页界面，没有账号口令，没有大小限制——就是自用够用。

```
┌────────────┐        HTTP         ┌──────────────────┐
│ Windows exe│ ──────────────────▶ │                  │
└────────────┘                     │  lan-share 服务端 │  SQLite + 文件目录
┌────────────┐        HTTP         │  0.0.0.0:8090    │  ./data/share.db
│ Android App│ ──────────────────▶ │                  │  ./data/files/
└────────────┘                     └──────────────────┘
```

## 功能

| | Windows 客户端 | Android App |
|---|---|---|
| 上传文件 | **把文件拖到 `LanShare.exe` 图标上、或直接拖进窗口**即上传；也可点「上传文件」 | 任意 App 的「分享」→ 选 LanShare；也可点「上传文件」 |
| 发送文字 | 窗口里「新建文字」 | 「新建文字」，或从别的 App 分享纯文本过来 |
| 查看列表 | 双击 exe 打开窗口，最新在前 | 打开 App，最新在前 |
| 下载 | 窗口里选中「下载 / 查看」 | 点条目 → 下载到系统「下载」目录 |
| 复制文字 | 选中文字条目点「复制文字」 | 点文字条目 → 复制；或长按 → 复制文字 |
| 删除 | 窗口里选中删除；或点「全选」显示勾选框，勾选后点「删除」批量删除 | 长按条目 → 删除；或点「全选」显示勾选框，勾选后点「删除所选」 |
| 在线升级 | 窗口「检查更新 / 升级到 x.y」一键升级并自动重启 | 顶部「更新」按钮一键升级，校验后调起系统安装 |

- 界面为深色现代风格，exe 与 App 观感一致。
- 列表按时间倒序（最新在最前）。
- 删除是**直接从服务器删掉文件**（无回收站），删完其他设备也看不到。
- 文件走分片上传（客户端 512 KiB / 1 MiB 一块），大文件和断网重试都不容易半途而废。
- 客户端里写死了两个服务端地址，启动时按顺序探测，谁先应答就用谁：
  - `192.168.1.88:8090`（家里局域网）
  - `10.91.66.88:8090`（EasyTier 虚拟局域网，不在家时用）

## 目录结构

```
server/lanshare_server.py   服务端（纯 Python 标准库 + SQLite，无第三方依赖）
windows/lanshare_win.py     Windows 客户端（PySide6 / Qt，深色现代界面 + 拖拽上传）
android/                    Android 客户端（纯 Java，无 AndroidX/Compose）
deploy/install.sh           把服务端装成 systemd --user 服务
deploy/lan-share.service.in 服务单元模板
deploy/publish.py           把客户端构建产物发布到 dist/ 并生成/更新 manifest.json
windows/_ver.py             Windows 客户端版本号（单一来源）
windows/lanshare.ico        应用图标（与安卓 App 同款：蓝底向上箭头）
windows/build_exe.ps1       一键打包 exe（可 -Version 指定版本；依赖 PySide6-Essentials）
```

## 服务端

要求：Python 3.8+，无第三方包。

```bash
# 直接跑（前台）
python3 server/lanshare_server.py --host 0.0.0.0 --port 8090 --data-dir ./data

# 装成用户级 systemd 服务（开机自启，推荐）
bash deploy/install.sh 8090
systemctl --user status lan-share.service
curl -sS http://127.0.0.1:8090/api/health
```

数据都在 `--data-dir` 下：`share.db`（元数据）+ `files/`（文件本体）。
备份就是打包这个目录。

### HTTP 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/health` | 健康检查 |
| GET | `/api/items?limit=N` | 列表，`created_at` 倒序 |
| POST | `/api/upload` | 单请求上传，原始字节放进 body，文件名放 `X-Filename` 头 |
| POST | `/api/uploads` | 分片上传第 0 步：`{name,size,mime,src}` → `{id,chunk_size}` |
| PUT | `/api/uploads/<id>?offset=N` | 上传一块（body 为原始字节） |
| POST | `/api/uploads/<id>/complete` | 合并分片 |
| DELETE | `/api/uploads/<id>` | 放弃一次分片上传 |
| POST | `/api/text` | 新建文字：`{text,title,src}` |
| GET | `/api/items/<id>/download` | 下载文件 |
| DELETE | `/api/items/<id>` | 删除条目（同时删磁盘文件） |
| GET | `/api/version` | 客户端升级清单：`{windows:{version,size,sha256,notes}, android:{version,versionCode,size,sha256,notes}}` |
| GET | `/download/<windows\|android>` | 下发最新客户端二进制（支持 Range，供在线升级用） |

## Windows 客户端

源码 `windows/lanshare_win.py`，用 Python 3 直接跑，或打包成单文件 exe：

```powershell
# 一键（推荐），可 -Version 指定版本：
powershell -ExecutionPolicy Bypass -File windows\build_exe.ps1 -Version 1.4
# 等价的手工命令：
pip install pyinstaller
python -m PyInstaller --onefile --windowed --name LanShare --distpath dist --workpath build --specpath . windows\lanshare_win.py
```

用法：

- **拖文件到 `LanShare.exe` 图标上** → 后台上传，完成后退出（可多选一起拖）。
- 双击 `LanShare.exe` → 打开列表窗口：看列表、刷新、上传、新建文字、下载、删除。
- 日志写在 `%LOCALAPPDATA%\LanShare\client.log`。

## Android 客户端

纯 Java，无 AndroidX / Compose，构建产物很小（600 KB 左右）。

```bash
cd android
# 需要 JDK 17+ 与 Android SDK（platform 36/37、build-tools）
echo "sdk.dir=/path/to/android-sdk" > local.properties
JAVA_HOME=/path/to/jdk ./gradlew assembleRelease
# 产物：app/build/outputs/apk/release/app-release.apk
adb install -r app/build/outputs/apk/release/app-release.apk
```

- 从微信 / QQ / 相册 等任意 App「分享」到 LanShare 即可上传（支持多文件分享）。
- 分享纯文本会存成一条「文字」条目。
- 下载的文件进系统「下载」目录。
- release 版本用 debug 密钥签名，方便直接侧载自用；要正式发布请换自己的 keystore。

## 在线升级（局域网内，不依赖 GitHub）

客户端可从**自己的服务端**拉取新版本并自动安装，全程不出局域网。

服务端多两个接口：`GET /api/version` 返回 Windows / Android 两份清单（版本、大小、sha256、说明），
`GET /download/<platform>` 下发二进制。产物和清单放在服务端 `dist/` 目录（默认 `./dist`，
可用 `--dist-dir` 改）：`dist/manifest.json` 是清单，`dist/windows/LanShare.exe`、
`dist/android/lan-share.apk` 是文件本体。

- **Windows**：窗口右上「检查更新」，或启动时自动检查；发现新版 → 下载到临时文件 → 校验 sha256 →
  用一个批处理在本进程退出后 `move` 覆盖自身并重启。也可命令行 `LanShare.exe --update`；
  `LanShare.exe --version` 打印当前版本。
- **Android**：顶部「更新」按钮 → 确认弹窗 → 下载到缓存 → 校验 sha256 → 用系统安装器安装
  （`ACTION_VIEW` + 自带只读 ContentProvider，需要「允许安装未知来源应用」，只在首次会提示）。

发布新版本：

```bash
# 1) 改版本号：Windows 在 windows/_ver.py；Android 在 app/build.gradle.kts(versionCode/versionName)
#    或构建时用 -PverCode= / -PverName= 覆盖
# 2) 构建客户端
powershell -ExecutionPolicy Bypass -File windows\build_exe.ps1 -Version 1.4
cd android && ./gradlew assembleRelease -PverCode=4 -PverName=1.3
# 3) 发布到服务端 dist/（自动算 sha256、自动读 APK 的 versionCode/versionName）
python3 deploy/publish.py \
  --windows windows/dist/LanShare.exe \
  --android android/app/build/outputs/apk/release/app-release.apk
```

`publish.py` 拷贝二进制到 `dist/` 并写好 `dist/manifest.json`；服务端**无需重启**即生效
（每次请求现读清单）。升级走明文 HTTP、无口令，与普通上传一致。

> 换机器时 `dist/` 不在 git 里（已被 `.gitignore` 忽略，避免把二进制塞进仓库），
> 重新 `publish.py` 一次或手动把旧的 `dist/` 拷过去即可。

## 局域网访问与防火墙（重要）

服务端只要绑 `0.0.0.0` 就能被同网段访问，但 Windows 主机这层还有防火墙：

1. **标准 Windows 防火墙**（管理员 PowerShell）：

   ```powershell
   New-NetFirewallRule -DisplayName "LanShare 8090 TCP" -Direction Inbound -Action Allow -Protocol TCP -LocalPort 8090 -Profile Any
   ```

2. **WSL2 镜像网络模式下还有 Hyper-V 防火墙**，这才是拦住局域网流量的那层。
   现象：本机和 WSL 里都能访问，别的设备 ping 得通但连端口超时。

   ```powershell
   New-NetFirewallHyperVRule -Name "LanShare 8090" -DisplayName "LanShare 8090" -Direction Inbound -Action Allow -LocalPorts 8090
   ```

3. 如果 Windows 主机自己也要用 `192.168.x.x` 这个地址（而不是 127.0.0.1）访问 WSL 里的服务，
   `%USERPROFILE%\.wslconfig` 里加：

   ```ini
   [wsl2]
   networkingMode=mirrored
   [experimental]
   hostAddressLoopback=true
   ```

   改完在 Windows 执行 `wsl --shutdown` 再重开。

## 换机器 / 重装后恢复

1. 装 Python3，`git clone` 本仓库。
2. 恢复 `data/` 目录（`share.db` + `files/`）。
3. `bash deploy/install.sh 8090`，确认 `curl http://127.0.0.1:8090/api/health`。
4. 按上面「防火墙」建两条允许规则。
5. 客户端：Windows 用 Release 里的 exe；Android 用 Release 里的 apk（或自行 `gradlew assembleRelease`）。

## 已知限制

- **无鉴权**：任何能连到这个端口的人都能上传/下载/删除。只应放在可信局域网（或 EasyTier 私有网）里。
- **明文 HTTP**：局域网内自用，未上 TLS。
- 服务端地址写死在客户端源码里（`Api.java` 的 `SERVERS`、`lanshare_win.py` 的 `SERVERS`）；换网段要改这两处并重新构建。

## License

MIT
