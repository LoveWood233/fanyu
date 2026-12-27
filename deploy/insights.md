# 管理员看板与经营分析

沿用[主部署指南](README.md)的示例目录。升级前按第 8 节备份、更新前后端，再以应用用户初始化一次新版应用。启动时会执行 [insights.sql](../server/insights.sql)，在原 SQLite 库增建汇总、报告和对话表。已有账号无需重新初始化。

## 分开配置数据库与模型

保留共享配置 `/etc/fanyu/runtime.env` 中的 `FY_DATA`。在服务器用密钥管理器另建以下两个 systemd 环境文件，每行 `变量名=值`，仅 root 可读，权限 `0600`。不要将这些值写入共享配置、前端构建变量、仓库或命令行。

| 私有文件 | 读取进程 | 设置 |
| --- | --- | --- |
| `/etc/fanyu/erp.env` | 销售同步 | `FY_DB_HOST`、`FY_DB_PORT`、`FY_DB_DATABASE`、`FY_DB_USER`、`FY_DB_PASSWORD`。只读账号只需查询 `dbo.tblRetail` 和 `dbo.tblStore` 中的门店编号与名称。要求 `FY_DB_ENCRYPTION=require`，按需设置 `FY_DB_TDS_VERSION`、`FY_DB_LOGIN_TIMEOUT`、`FY_DB_QUERY_TIMEOUT` |
| `/etc/fanyu/insights.env` | Web API 和报告任务 | `OPENAI_API_KEY`。两小时经营分析、单量预测及追问使用 `gpt-6.2-sol`。小时素材总结及指标解读使用 `FY_ANALYSIS_MODEL`，默认 `gpt-5.4-mini`。账号需能使用相应模型、Responses API 和严格 JSON Schema 输出 |

数据库驱动使用独立虚拟环境。旧版 SQL Server 如需专用 `FREETDSCONF` 或 `OPENSSL_CONF`，只在 `erp.env` 设置配置文件路径，供同步进程读取，不修改系统或 Web 的 TLS 配置。模型调用会产生费用，发送汇总数据、人员代号、素材编号和相关追问上下文。请勿在追问中输入客户资料或密钥。

用 `sudo systemctl edit fanyu-api.service` 在独立的配置片段加入以下两行。后续更换模型密钥需重启 API，报告进程下一次启动会重新读取。

```ini
[Service]
EnvironmentFile=-/etc/fanyu/insights.env
```

## 安装与启动

从当前版本源码仓库根目录运行。新建的两个服务均为一次性任务，先手动核验，再启用计时器。

```sh
sudo python3.12 -m venv /srv/fanyu/erp
sudo /srv/fanyu/erp/bin/python -m pip install -r requirements-erp.txt
sudo install -m 0644 deploy/systemd/fanyu-insights.* deploy/systemd/fanyu-erp-sync.* /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl restart fanyu-api.service
sudo systemctl start fanyu-erp-sync.service
sudo systemctl start fanyu-insights.service
sudo journalctl -u fanyu-erp-sync -u fanyu-insights -n 20 --no-pager
sudo systemctl enable --now fanyu-erp-sync.timer fanyu-insights.timer
systemctl list-timers 'fanyu-*'
```

- **销售同步**每分钟启动，首次读取近 365 天，每天北京时间 02:00 后重刷，每小时首次同步回查最近 8 天，覆盖上周同日和跨日修订。其余分钟更新今天和昨天。长期无数据时会追溯最近有单日期及此前 90 天。同步失败保留已同步结果。连接中断随下次分钟任务重试，其他同步错误五分钟后重试。登录失败暂停重试，修复连接后用下方命令手动恢复。
- **经营报告**每小时第 2 分钟运行，统计刚结束的一小时。小时总结由模型选择重点并给出选材建议，员工、管理员及成片入库数量按网站记录分别填写。经营分析取最近结束的偶数整点前两小时，已成功的同一期直接复用。时间统一按北京时间，包含起点、不含终点。停机恢复后补跑最近一期，中间缺期可指定时段回填。
- **未配置模型**时仍显示基础统计。未同步的销售数据不填零。偶数整点的基础报告如缺少销售快照，下一小时会在同步进度覆盖该时段后补入当期数据，并标为历史复盘。已生成的 AI 报告保持原样。
- **销售同步延迟**时，报告注明当时取得的数据截止时间，时段不完整时不计算新增或预测。同步恢复后，重新打开报告、查看明细或追问时会从最新账本按原截止时点补算，以「销售补算」区分。补算本身不调用模型，不改写原分析，后续改单仍可能影响补算值。
- **经营解读**由服务器计算对比方向、联合变化、门店贡献和收款标记分布。模型从核算过的事实句中挑选最能解释各项变化的内容并撰写核查建议。占比按页面上两位小数之差显示百分点。内容投稿使用相邻两个完整时段比较。追问会收到相同的已核算数据。
- **新增销售单预测**另发一次独立请求，只传星期、小时、历史单量和同一时点的进度。没有足够可用样本时留空。预测服务未返回结果时保留简报并提示。已归档的旧区间和旧分析维持原样。

## 补入更早的历史记录

先检查 `erp_state.first_day`，从这个日期的前一天开始往前分批读取。每批的起止日期都包含在内，须和已有区间相邻或重叠。补历史时使用与分钟同步相同的只读账号，仍只取门店、分钟级汇总。每批完成后一次性写入网站，后续年度滚动刷新保留已补入的早期记录。

在业务低峰、网站库已备份时运行下面的示例。将两个日期换成实际批次边界。先暂停分钟计时器并等待当次同步结束，脚本退出时自动恢复。

```sh
(
  set -eu
  FIRST=2024-01-01
  LAST=2024-03-31
  sudo systemctl stop fanyu-erp-sync.timer
  trap 'sudo systemctl start fanyu-erp-sync.timer' EXIT
  while systemctl show -p ActiveState --value fanyu-erp-sync.service | grep -Eq '^(activating|active|deactivating)$'; do
    sleep 1
  done
  sudo systemd-run --wait --pipe --collect --uid=fanyu --working-directory=/srv/fanyu/app \
    -p EnvironmentFile=/etc/fanyu/runtime.env -p EnvironmentFile=/etc/fanyu/erp.env \
    /srv/fanyu/erp/bin/python -m server.erp_sync --start "$FIRST" --end "$LAST" --force
)
```

对账时先在源库按单据日期独立汇总，再与网站逐日比对单数、销售额和已标收款单数。任一单据缺金额时，该日金额和单均金额留空。录入日期与单据日期不一致、录入时间缺失或全天仅有零点记录的日期，保留日总数，跳过无法对齐的分时复盘。历史报告按本次读取的账本复算，之后发生的改单可能使当前明细与原报告不同。

## 复盘与验收

**隔离验收正式接口。** 选择有投稿且有销售记录的历史时段，用其北京时间偶数整点作为结束时间。以下示例先只核对输入，不发起付费请求。执行前确保服务器有容纳网站 SQLite 库副本的空闲内存。

```sh
END=$(TZ=Asia/Shanghai date -d yesterday +%FT16:00)
sudo systemd-run --wait --pipe --collect --uid=fanyu --working-directory=/srv/fanyu/app \
  -p EnvironmentFile=/etc/fanyu/runtime.env -p EnvironmentFile=-/etc/fanyu/insights.env \
  /srv/fanyu/venv/bin/python -m server.verify_insights --end "$END"
```

在命令末尾加 `--call-api` 执行正式验收，全程最多六次付费请求。包括一份小时总结、一份两小时分析、一次独立预测、四项指标共用的一次解读和两轮追问。命令以只读方式复制网站库到内存，复用正式应用及同一模型接口。测试管理员、报告和问答均只存在于副本。返回成功要求取得新响应、建议、追问和包含中心估计的区间，且回答的投稿数和销售单数与快照一致。缺少密钥、缺少实际样本或接口出错时终止。

**写入网站的正式复盘。** 以下命令用于恢复同步和回填报告。

第一个在修复数据库登录问题后执行一次。第二个对已结束的历史时段发起正式分析，将 `END` 换为覆盖业务记录的北京时间偶数整点。附加 `--kind media` 可单独补素材小时报，允许任一整点。成功报告不会被重写。

```sh
sudo systemd-run --wait --pipe --collect --uid=fanyu --working-directory=/srv/fanyu/app \
  -p EnvironmentFile=/etc/fanyu/runtime.env -p EnvironmentFile=/etc/fanyu/erp.env \
  /srv/fanyu/erp/bin/python -m server.erp_sync --force

END=$(TZ=Asia/Shanghai date -d yesterday +%FT16:00)
sudo systemd-run --wait --pipe --collect --uid=fanyu --working-directory=/srv/fanyu/app \
  -p EnvironmentFile=/etc/fanyu/runtime.env -p EnvironmentFile=/etc/fanyu/insights.env \
  /srv/fanyu/venv/bin/python -m server.insight_worker --at "$END" --retry
```

1. 在手机和电脑用管理员打开「数据看板」。按小时对照素材库，分别核对员工和管理员上传、成片入库及其引用。账号角色按当前记录，成片入库人未必是制作人。员工和接入令牌访问看板接口应返回 403。
2. 在「数据库概况」核对 7、30、90 天趋势和门店明细。以单据日期 `FDate` 统计销售类收款单（`FType=0 AND (FCanceled=0 OR FCanceled IS NULL)`）。审核字段可能为空，不作筛选。销售额取 `FSaleAmount` 合计，未扣退货。单均金额按总额除以单数，已收款单占比按 `FMoneyReceived=1` 的单数计算，其他状态不判作欠款，不据此认定现金到账。当天比较按录入时间对齐上周，时间缺失时暂停同期比较。趋势和每日明细保留往日全天，只将当日统计到所选时点。
3. 用有数据且尚未生成的时段验证正式接口。报告任务应返回 `completed`，并核对 `insight_reports` 对应记录的 `ai=1` 和 `api_ref IS NOT NULL`。`cached` 只表示已有记录，`unconfigured` 表示未配置。确认指标下有 AI 总结和 AI 建议，在「AI 经营分析」追问一次并刷新，切换管理员验证对话隔离。
4. 历史复盘要求同步进度覆盖报告结束时点，连接中断后仍可回看已覆盖的时段。选择已结算的两小时区间核对实际单数、区间和中心估计。销售和视频没有直接归因关系。

## 销售单量回测

每个偶数整点后首次成功同步时，ERP 进程另取此前 365 天及当天的单量分组，压缩保存在 `forecast_history`。只读查询需有 `FDate`、`FType`、`FCanceled`、`FMakeTime`、`FAccountTime`、`FReceiveDate` 权限。查询失败保存原样本，过期样本不会用于新预测。

- 每两小时只引入当时能确认的单数。单据日期、录入、记账、收款日期中最晚时间必须早于预测起点，时间缺失时不作为输入。历史误差中的每个估计也用其自身截止时点的数据。无完整首次入库与修订日志时，这种重建无法还原所有延迟入库、事后改单或删除。
- 同星期同时段的近八周至少四个有效样本且有非零值才预测。按工作日和周末分别取此前 2 至 56 天的同时段中位数，按同一时点的入账进度调整。模型另给独立估计，修正幅度受历史误差限制，按一半权重融入。用此前第 7 至 90 天同时段的标准化绝对误差估计约八成覆盖的区间，至少需要 28 个误差样本。
- 预测全部冻结后，再按单据日期和录入小时核算实际值，包含后补及未标记收款的销售单。日内录入时间无法归属时整天暂停评分。未给预测的时段单列。旧规则重算由同一模型在近四次及全部可用周之间选择，旧区间的中点只用作误差对照。另列固定四次、八周的结果。历史重算不能代替原始线上记录。

以下命令在应用目录、受保护的后端环境运行。示例使用网站数据目录下的私有子目录。首次只核对输入，不收费。窗口前需至少 146 天用于计算历史估计和误差，结束日期选已过完的营业日。

```sh
set -eu
umask 077
OUT=$(mktemp -d "$FY_DATA/replay.XXXXXXXX")
export OUT
python - <<'PY'
import os, sqlite3
from pathlib import Path
src = Path(os.environ['FY_DATA']) / 'fy.sqlite3'
db = sqlite3.connect(src.resolve().as_uri() + '?mode=ro', uri=True)
stamp, data = db.execute('SELECT synced_at,payload FROM forecast_history WHERE id=1').fetchone()
(Path(os.environ['OUT']) / 'snapshot.json.gz').write_bytes(data)
print('快照时间', stamp)
PY
START=$(TZ=Asia/Shanghai date -d '90 days ago' +%F)
python -m server.backtest_forecast "$OUT/snapshot.json.gz" "$OUT/answers.ndjson" --start "$START" --days 90
```

核对同步时间及样本量。末条命令加 `--call-api` 后，每个合格时点独立请求一次正式模型，90 天全天最多 1,080 个时点，失败重试可能产生额外费用。仅分析 08:00 至 22:00 可加 `--daytime`。已有匹配的模型记录时，保持相同的窗口参数，加 `--csv "$OUT/result.csv"` 可离线复算。原始快照、模型记录和逐行结果只保存在私有目录，不提交仓库。程序不写网站报告。

命中按实际值落在上下限之间计算。平均区间宽度为上限减下限。80% 区间评分为宽度加十倍越界距离，越低越好。另报平均绝对误差、绝对误差之和与实际总量之比，以及误差不超过五单的比例。

## 回滚

先停用两个计时器并停止对应任务。保留数据副本，切回匹配的前后端版本，只移除本次新增的 API 配置片段，执行 `systemctl daemon-reload` 并重启 API。新增表可保留；如需恢复备份，先核对备份后的新增上传和账号变更。
