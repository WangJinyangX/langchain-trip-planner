# 行程结果页的状态和写入边界

[Result.vue](../../frontend/src/views/Result.vue) 读取保存版本、刷新访问权限并协调地图、活动草稿和提案。所有者从工作台进入结果页时只发起一次导航。同行者仍进入只读视图。Java 负责最终鉴权和版本校验，客户端隐藏按钮无法替代服务端校验。

| 操作 | 维护入口 | 对应状态及回归 |
| --- | --- | --- |
| 分享 | [TripShareDialog.vue](../../frontend/src/components/trip/TripShareDialog.vue) | 创建后仅本次窗口显示链接，关闭清除，重新打开默认不允许提交建议。采纳建议后通知结果页刷新。见 [trip-suggestions](../../frontend/e2e/trip-suggestions.spec.ts) |
| 按日改排 | [useTripRevision.ts](../../frontend/src/composables/useTripRevision.ts) | 校验日期、活动或时间窗，携带行程和规划版本发起预览。用户确认提案后才更新行程。见 [final-planning](../../frontend/e2e/final-planning.spec.ts) |
| 景点替换 | [useActivityReplacement.ts](../../frontend/src/composables/useActivityReplacement.ts) | 定位原景点所属日。未保存的行程使用内嵌约束。读取不到匹配版本的规划约束时，先重新打开已存行程。不可替换锁定或已完成的活动。确认候选仅改编辑草稿，取消还原，保存沿用版本检查。见 [replacement](../../frontend/e2e/replacement.spec.ts) |
| 日期导航 | [useTripDayNavigation.ts](../../frontend/src/composables/useTripDayNavigation.ts) | 统一展开指定日期、全部日期和定位待处理活动，保留行程时区与当前日的选择规则。见 [traveler-journey](../../frontend/e2e/traveler-journey.spec.ts) |

按[贡献指南](../../CONTRIBUTING.md)启动隔离验证服务。在 `frontend/` 运行 `npm ci`、`npm run build`，安装 Chromium 后运行 `npx playwright test e2e/replacement.spec.ts e2e/final-planning.spec.ts e2e/trip-suggestions.spec.ts`。本机回环测试使用合成账号和离线地图，浏览器禁止解析外部域名。完整回归还需要独立的公开注册环境和 Mailpit。
