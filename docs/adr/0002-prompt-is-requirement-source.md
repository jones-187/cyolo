# 周期任务以 prompt 为唯一需求来源

周期任务的原始需求只写在网关 prompt 里，每次运行经标准输入全文进入任务上下文；工作区不再保存需求副本。

原因：prompt 在宿主机状态目录，任务改不到，能防止任务自己放宽或改写原始需求；prompt 每轮本来就在输入里，副本不会带来新信息。

## Considered Options

- 在 `tasks/<slug>/requirement.md` 保存副本，冲突时以 prompt 为准：2026-12-23 这样做过。副本在工作区里任务可写，且 prompt 更新没同步到副本时会分叉（2026-12-28 出现 prompt 写死 11 个业务仓库），2026-12-28 删除。
- 以 `requirement.md` 为准：任务可以直接改需求，没有可信锚点。

## Consequences

- 改需求要改网关 prompt（`PATCH /v1/tasks/<id>`）。
- `tasks/<slug>/` 只放经验、脚本和状态文件，不放需求副本。
