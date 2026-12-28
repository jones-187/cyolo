# 周期任务以 prompt 为原始需求唯一来源

每个周期任务的需求存两份：网关 prompt 和工作区的 `tasks/<slug>/requirement.md`。两者冲突时以 prompt 为准，任务运行时先用 prompt 更新 `requirement.md` 再执行。

原因：`requirement.md` 在工作区里，任务有写权限；只有宿主上的 prompt 用户能改、任务改不到。拿 prompt 当锚点，任务就不能自己放宽或改写原始需求。

## Considered Options

- 以 `requirement.md` 为准：任务可以直接改需求，没有可信锚点。
- 两边手动同步：会分叉。2026-12-28 已出现 prompt 写死 11 个业务仓库、`requirement.md` 改成动态解析 business.md 的情况。

## Consequences

- 改需求要改网关 prompt（`PATCH /v1/tasks/<id>`）；直接改工作区 `requirement.md` 会在下次运行被 prompt 覆盖。
- prompt 全文必须在创建或修改任务时写完整，不能只写指向 `requirement.md` 的指针，否则新任务首次运行没有需求。
