# ThinkPad：在 GNOME Wayland 主会话更新 DesktopUse

适用范围：Ubuntu 26.04、GNOME Shell 50.1、GJS 1.88，用户扩展 `desktop-use@local`。2026-12-16 在 ThinkPad 上从 v1 切换到 v2，Shell 进程未重启，原焦点恢复，切换前后均能枚举 10 个窗口。机制依赖当前 Shell 的模块缓存与扩展管理器实现，不适用于任意第三方扩展。

## 先判断更新类型

- 只更新 `desktop-native`：无需重载 Shell 扩展。
- 运行中的桥已提供 `BridgeRevision`，且只有 `bridge.mjs` 改变：走日常更新。
- 已启用的 v1 没有上述方法，磁盘上是已经审查的 v2：可以使用下方的一次性迁移。
- 新安装、启动入口或元数据有变动、GNOME 主版本变化：优先保存工作并注销再登录。不要为此重启 Wayland 下的 Shell。

先按 DeviceManagement 的变更流程保留可恢复的旧版本。使用当前桌面用户，在已登录的图形会话执行。源码和安装器由 `~/ACodeSpace/push/DesktopUse` 维护；这里不保留构建产物或运行日志。

## 日常更新与验收

```bash
cd ~/ACodeSpace/push/DesktopUse
uuid=desktop-use@local
dest=${XDG_DATA_HOME:-$HOME/.local/share}/gnome-shell/extensions/$uuid
revision() {
    gdbus call --session --dest org.gnome.Shell \
        --object-path /org/gnome/Shell/Extensions/DesktopUse \
        --method org.gnome.Shell.Extensions.DesktopUse.BridgeRevision
}
gnome-shell --version
gnome-extensions info "$uuid"
pgrep -x gnome-shell
revision
```

已支持版本回执时运行 `./gnome/install --force`。固定的 `extension.js` 在启用时以桥文件的 SHA-256 作为模块 URI 的版本参数，使 GJS 重新导入变更后的代码。安装器会检查运行中的摘要。更新会短暂断开扩展服务，等当前操作结束再执行。

```bash
gnome-extensions info "$uuid"
sha256sum "$dest/bridge.mjs"
revision
pgrep -x gnome-shell
desktop-native doctor
desktop-native windows
```

确认 `ACTIVE`、`revision` 返回的摘要与磁盘一致、`windowExtension` 为 `true`，且原 Shell PID 不变。重新获取窗口 ID，旧 ID 在重新启用后失效。有需要时用新 ID 截取一个已知窗口，核对 PNG 后删除。不要把窗口标题或截图提交到仓库。

## 一次性迁移：当前仍是 v1，磁盘已装 v2

GNOME 50.1 的 [ReloadExtension](https://github.com/GNOME/gnome-shell/blob/50.1/js/ui/shellDBus.js#L488) 返回不支持。[扩展管理器](https://github.com/GNOME/gnome-shell/blob/50.1/js/ui/extensionSystem.js#L455) 会缓存已导入的入口。`gnome-extensions install --force` 只覆盖文件，开关扩展也可能继续运行 v1。

1. 确认 `gnome-extensions info` 显示 **Version: 1、State: ACTIVE**，`revision` 报 `UnknownMethod`。其他错误先查登录会话、扩展状态与总线。确认 `metadata.json` 是同一 UUID 的 v2，且安装目录就是上面的 `dest`。
2. 在 DesktopUse 仓库构建并逐个对照以下文件。只在已审核源码、三个 `cmp` 均成功时继续。若尚未安装 v2，先按项目说明安装；旧入口不能返回新版摘要时，核对磁盘内容后再判断。

```bash
./gradlew :gnome:assembleExtension
for f in metadata.json extension.js bridge.mjs; do
    cmp "gnome/build/extension/$uuid/$f" "$dest/$f" || break
done
```

3. 在本机按 `Alt+F2`，输入 `lg` 并回车，确认已进入 **Looking Glass → Evaluator**。下面是只针对 DesktopUse v1 → v2 的单行表达式。它在 Shell 进程内运行，先加载新入口再停用旧实例；若新实例启用失败，尝试恢复旧实例。仅在 Evaluator 中执行一次。

```js
const ext=Main.extensionManager.lookup('desktop-use@local'); if(!ext || ext.metadata.version!==1 || ext.state!==1) throw Error('Expected active v1'); const prev=ext.stateObj; const entry=ext.dir.get_child('extension.js'); const digest=GLib.compute_checksum_for_bytes(GLib.ChecksumType.SHA256,entry.load_bytes(null)[0]); const mod=await import(entry.get_uri()+'?sha256='+digest); const metadata=JSON.parse(new TextDecoder().decode(ext.dir.get_child('metadata.json').load_contents(null)[1])); if(metadata.uuid!==ext.uuid || metadata.version!==2 || prev!==ext.stateObj || ext.state!==1) throw Error('Extension changed'); const next=new mod.default({...metadata,dir:ext.dir,path:ext.path}); prev.disable(); try {await next.enable(); ext.stateObj=next; ext.metadata=metadata} catch(err){try {next.disable()} finally {prev.enable()}; throw err}; 'DesktopUse v2'
```

4. 看到 `DesktopUse v2` 后按 `Esc` 退出，按上面的验收步骤检查。隔离会话中还验证过单窗 PNG 和再次禁用、启用。此方法使用 GNOME 私有实现；升级 Shell 后要先在独立会话验证，不能仅改版本号复用。

## 失败与恢复

出现异常先检查 `gnome-extensions info` 和 `revision`。旧实例恢复只影响当前会话，磁盘仍可能是新版本。若需回退，恢复此前保留的整套扩展文件；入口未变且桥可重载时用对应旧源码的安装器重载，否则保存工作后注销再登录。扩展异常影响桌面时，用 `gnome-extensions disable desktop-use@local` 暂停扩展，再处理磁盘版本。无需 sudo 或更改 Shell 的全局安全设置。
