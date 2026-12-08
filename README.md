# PsyMemory

在 DSH Desktop 中导入档案、核对提取结果，并沿时间、人物和关联事件回看记忆。

## 0.3.10 候选

本仓库保存可公开的工作台程序和预构建界面，自有源码采用 MIT。版本 0.3.10 正在进行作者验收，npm 和 GitHub Release 的正式发行待批准。

## 使用

在 DSH Desktop 的工作台市场安装 PsyMemory，按提示准备同版本的 Windows x64 运行组件，再从左侧工作台切换器打开 PsyMemory。首次进入可先浏览界面，在设置中填写你自己的模型服务和密钥，再导入材料并发起提取。

确认卡片中的候选内容后，可以在记忆图谱查看相互关联的事件与人物。工作台使用 DSH 原生会话，你可以随时切回普通会话。

## 运行组件与数据

工作台包包含业务程序。Windows x64 的 Python 解释器和第三方依赖通过独立运行组件提供，组件与工作台使用同一版本。发行后从本仓库的 GitHub Releases 下载组件及其 SHA-256，再使用随附的 `scripts/install-runtime.ps1` 校验安装。

SQLite、模型配置和个人档案存于 DSH 数据目录，与工作台安装包分别保存。使用外部模型提取时，按工作台展示的授权范围发送所选材料。密钥输入留空会保留已保存的值。

## 公开资料示例

[黄仁勋公开生平](examples/jensen-huang/README.md)提供 Markdown 和 JSON 两种材料，用于导入、提取与界面演示。材料依据学校和 NVIDIA 官方公开页面整理，并逐条保留来源。

## 开发与复核

`package.json`、`cordis.patch.yml`、`dsh/` 和 `lib/` 位于仓库根目录，业务程序在 `app/`。客户端已经构建。安装所用源码和候选包由固定 Git 提交生成，`build-info.json` 记录来源，发行回执记录安装包的 SHA-256。

更新见 [CHANGELOG](CHANGELOG.md)，第三方许可见 [THIRD_PARTY_NOTICES](THIRD_PARTY_NOTICES.md)。首发验收目标为 Windows x64，其他平台的运行组件仍待验收。
