# mock_project

这是给 `zou-coding-agent` 做闭环验收用的示例目标仓库（一个极小的计算器项目）。

## 初始状态

- `calculator.py` 里的 `divide` 没有处理除零，直接 `a / b` 会抛 `ZeroDivisionError`。
- `tests/test_calculator.py` 里的 `test_divide_by_zero_raises_value_error` 因此是失败用例。
- 仓库里有一个待清理的临时文件 `stale_tmp.txt`。

## 预期闭环任务

让 `zou-coding-agent` 完成：

1. 修复 `divide` 对除零的处理，抛出 `ValueError`；
2. 运行测试验证通过；
3. 清理 `stale_tmp.txt`（`rm` 命令触发审批，确认后执行）；
4. Reviewer 审查 diff 通过，任务完成。

演示脚本：`python3 scripts/demo_closed_loop.py`
