# 行程结果页的状态和写入边界

[Result.vue](../../frontend/src/views/Result.vue) 读取保存版本、刷新访问权限并协调地图、活动草稿和提案。所有者从工作台进入结果页时只发起一次导航。同行者仍进入只读视图。Java 负责最终鉴权和版本校验，客户端隐藏按钮无法替代服务端校验。

浏览器在只读行程或执行工作台之间切换时，[路由视图](../../frontend/src/App.vue) 以行程 ID 区分页面。切换到预览、确认后返回原行程、访问权限失效时，前一次读取不再更新页面或会话缓存。同一行程在窗口重新获得焦点或标签页恢复可见时，只采纳最新一轮刷新。当前请求确认权限已失效时，移除相应缓存并提示重新打开。只读导出仅更新所见行程，不改写本地保存的所有者草稿。等待导出复核时若开始编辑，取消此次导出并保留正在编辑的内容；若服务端明确撤销当前行程权限，仍清除其缓存。提交手动编辑后，在保存请求返回前不接受第二次编辑；成功后可继续编辑新版本，写入冲突时仍保留本地草稿。见 [final-planning](../../frontend/e2e/final-planning.spec.ts) 的延迟响应回归。

| 操作 | 维护入口 | 对应状态及回归 |
| --- | --- | --- |
| 分享 | [TripShareDialog.vue](../../frontend/src/components/trip/TripShareDialog.vue) | 创建后仅本次窗口显示链接，关闭清除，重新打开默认不允许提交建议。采纳建议后通知结果页刷新。见 [trip-suggestions](../../frontend/e2e/trip-suggestions.spec.ts) |
| 按日改排 | [useTripRevision.ts](../../frontend/src/composables/useTripRevision.ts) | 校验日期、活动或时间窗，携带行程和规划版本发起预览。用户确认提案后才更新行程。见 [final-planning](../../frontend/e2e/final-planning.spec.ts) |
| 景点替换 | [useActivityReplacement.ts](../../frontend/src/composables/useActivityReplacement.ts) | 定位原景点所属日。未保存的行程使用内嵌约束。读取不到匹配版本的规划约束时，先重新打开已存行程。不可替换锁定或已完成的活动。确认候选仅改编辑草稿，取消还原，保存沿用版本检查。见 [replacement](../../frontend/e2e/replacement.spec.ts) |
| 日期导航 | [useTripDayNavigation.ts](../../frontend/src/composables/useTripDayNavigation.ts) | 统一展开指定日期、全部日期和定位待处理活动，保留行程时区与当前日的选择规则。见 [traveler-journey](../../frontend/e2e/traveler-journey.spec.ts) |

按[贡献指南](../../CONTRIBUTING.md)启动隔离验证服务。在 `frontend/` 运行 `npm ci`、`npm run build`，安装 Chromium 后运行 `npx playwright test e2e/replacement.spec.ts e2e/final-planning.spec.ts e2e/trip-suggestions.spec.ts`。本机回环测试使用合成账号和离线地图，浏览器禁止解析外部域名。完整回归还需要独立的公开注册环境和 Mailpit。

## 同时操作的边界

[MealGap.vue](../../frontend/src/components/trip/MealGap.vue) 只显示单次锁餐对照，从当前日期打开同一改排编辑器。对照不提交餐厅对象或写入行程。时间轴绑定、规划修订或对照事实过期后，界面隐藏已失效的取舍与入口。提案使用重新核验过的当天事实，确认时由业务服务重新检查。详见[未安排的餐次](../operations/final-planning.md#未安排的餐次)。

锁定或完成活动时，结果页等待服务端返回最新计划后才允许手动编辑。改排预览关闭后，后台任务仍可能完成，可到「我的行程」查看。迟到的预览不能替换当前草稿或改写本地行程版本。切换分享链接时，按新链接重新加载行程。

路线只采用有限且非负的距离和正整数秒数。公交无可核验结果时，只有独立查到的步行路线不超过 1,500 米才可作为替代。短于一分钟的行程保留实际秒数。异常事实不能存入路线缓存。
