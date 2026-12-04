# BOSS 近三天沟通扫描使用说明

## 在桌面应用使用

1. 通过根目录 `启动求职进度台.cmd` 打开应用，进入「知识积累」，点击「BOSS 近三天沟通」。
2. USB 连接 Android 手机，开启 USB 调试并在手机上授权此电脑。
3. 手机打开 BOSS 直聘「消息 → 聊天 → 全部」，保持解锁。
4. 点击「开始新扫描」。脚本先连续遍历近三天联系人清单，再逐条进入聊天、向上翻到职位卡片、读取岗位和可见 JD。
5. 完成后自动保存至「知识积累 → 求职记录 → BOSS沟通」。点击「查看汇总文档」打开可编辑表格。

面板显示阶段、发现人数、已处理岗位、待处理数量、三个日期各自的数量和截止依据。关闭面板不停止脚本。停止或中断后，可点击「继续未完成的扫描」。

## 完成与恢复

- 以当次手机日期计算今天、昨天、前天三个自然日。例如 2026-12-04 对应 12 月 2、3、4 日。
- 只有列表覆盖已确认、清单岗位均处理成功、文档成功入库，才显示完整完成。仅检查列表的终态为 `listed`。
- 卡片缺失、日期不明、页面变化、手机断开、超过翻页上限时保留清单和检查点，显示部分结果。
- 恢复时重新确认列表和边界，复用已核对岗位，重试失败岗位。手机、日期或数据版本变化时要求新建扫描，保留原检查点。
- 恢复后的导出另存为文档快照，保留此前的人工编辑。重复查看进度不改写文档。

## 日期与覆盖规则

- 列表右下角 `tv_time_v2` 是最新消息时间。`20:52` 为今天，星期和月日解析为实际日期；当前布局 `tv_time` 是薪资。
- 按双方最新消息时间分类。同一联系人 2 日聊过、3 日又聊过，归入 3 日，不会在两个日期重复出现。
- 跳过职位发布通知。按 HR、列表公司、列表岗位识别联系人，职位卡片完整公司名变化不影响去重。
- 慢速短距离翻页。前后页面必须存在联系人重叠，跳页时自动小幅回退，无法恢复则中断。
- 遇到第一条早于范围的非置顶联系人时停止下滑。同屏日期顺序矛盾时报告异常，不继续向旧日期探测。能识别到的置顶标记单独处理。
- 进入聊天并返回后，重新读取页面及坐标。第二阶段只处理清单中的目标；边界可见但仍有目标未找到时，标记不完整，不继续下翻。

## 设备设置和独立运行

需要 Python 3 和 Android SDK Platform Tools，无第三方 Python 依赖，不使用云端 OCR 或模型。面板「设备设置」可填写 ADB 路径和手机序列号；单台手机、自动发现正常时可留空。设置会保存在本机。

双击根目录 `读取BOSS近三天沟通.cmd` 可独立运行并自动保存到项目知识库。命令行会显示阶段进度。

```powershell
# 自动创建独立输出目录并入库
npm run boss:scan

# 指定设备
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/boss-import.ps1 -AdbPath "D:\Android\platform-tools\adb.exe" -Serial "设备序列号"

# 继续未完成扫描
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/boss-import.ps1 -ResumeDirectory "D:\项目\data\boss-import\扫描编号"

# 只输出文件
python scripts/boss_recent_contacts.py --output data/boss-import/my-new-run

# 仅验证列表覆盖，终态 listed
python scripts/boss_recent_contacts.py --list-only --screenshots
```

Python 命令加 `--database data/career.sqlite` 自动入库。新扫描拒绝覆盖已有结果目录；使用新目录或 `--resume`。Ctrl+C 保留检查点。扫描仅进行查看、返回和滑动；查看聊天可能将消息标记为已读。

## 输出与排查

每次输出位于 `data/boss-import/<扫描编号>/`。

| 文件 | 用途 |
|---|---|
| status.json | 阶段、逐日数量、进度、完成状态、文档编号 |
| manifest.json | 近三天联系人清单和边界证据 |
| result.json | 已处理岗位、待处理清单、知识编辑器正文 |
| 沟通岗位汇总.md | 可单独打开的表格和详情 |
| pages.jsonl、pages/*.xml | 每页联系人、时间和界面结构 |
| pages/*.png | 使用 --screenshots 时保存的本机截图 |
| process.log | 桌面端启动脚本的错误日志 |

启动器检查前端、Rust 源码和扫描脚本的更新时间，避免只更新脚本却运行旧程序。BOSS 升级改变资源 ID 时仍需要适配解析，可使用页面证据复现问题。

## 回归测试

```powershell
npm run test:boss
npm run test:knowledge
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/desktop.ps1 test
```

测试覆盖三天边界、跨年、时间和薪资区分、通知过滤、翻页跳过后回退、聊天返回后的列表位置变化、到达边界禁止继续下滑、未知日期、取消、完整脚本到数据库导出、恢复重试和检查点保护。回放测试替换设备传输；实机适配仍以当前 BOSS 布局为准。
