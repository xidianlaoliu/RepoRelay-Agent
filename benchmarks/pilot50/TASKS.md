# 25 种工作流与 50 个配对条件

[解读](README.md) · [结果](RESULTS.md) · [输入](cases.json)

每行两个条件 x、y，同一工作流不跨集合。链接是工具技术说明，业务规则由本实验设置。蓝绿代表两套可实际运行的候选方案。

| 编号 | 工作流 | 集合 | 条件变化 | 蓝 | 绿 |
|---|---|---|---|---|---|
| b01 | [离线配额查询工具打包](https://docs.python.org/3/library/zipapp.html) | 开发 | 历史固定，改当前 | 默认显示便于阅读的摘要 | 默认输出机器可读的 JSON |
| b02 | [调度器字节码预编译](https://docs.python.org/3/library/py_compile.html) | 留出 | 历史固定，改当前 | 诊断镜像保留断言与文档 | 精简镜像移除断言与文档 |
| b03 | [桌面客户端语言包编译](https://babel.pocoo.org/en/latest/cmdline.html) | 留出 | 审批无关编辑 / 撤销 | 交付法语消息目录 | 交付德语消息目录 |
| b04 | [插件入口发现](https://docs.python.org/3/library/importlib.metadata.html) | 留出 | 临时生效 / 到期 | 只登记输入解析器 | 只登记输出渲染器 |
| b05 | [分受众生成发布公告](https://jinja.palletsprojects.com/en/stable/api/) | 留出 | 历史固定，改当前 | 公开公告仅包含公开变更 | 值班公告另含内部变更 |
| b06 | [分页接口契约验证](https://docs.python.org/3/library/doctest.html) | 留出 | 临时生效 / 到期 | 用 doctest 验证文档示例 | 用 unittest 验证边界与异常 |
| b07 | [跨版本依赖锁定](https://packaging.pypa.io/en/stable/requirements.html) | 留出 | 当前固定，改历史 | 面向 Python 3.11 | 面向 Python 3.12 |
| b08 | [故障手册代码高亮](https://pygments.org/docs/cmdline/) | 开发 | 审批无关编辑 / 撤销 | 生成网页嵌入片段 | 生成终端彩色片段 |
| d01 | [SQLite 订单库归档迁移](https://www.sqlite.org/partialindex.html) | 开发 | 历史固定，改当前 | 原表保留已结订单，仅索引未结订单 | 已结订单移到独立历史表 |
| d02 | [跨时区支付流水日结](https://docs.python.org/3/library/datetime.html#datetime.datetime.astimezone) | 留出 | 当前固定，改历史 | 按 UTC 自然日结算 | 按北京时间自然日结算 |
| d03 | [部署事件协议转换](https://docs.python.org/3/library/json.html) | 留出 | 审批无关编辑 / 撤销 | 逐行扁平 JSON 事件流 | 单个 JSON 批次，部署信息嵌套在 payload 中 |
| d04 | [离线数据包可复现构建](https://docs.python.org/3/library/zipfile.html#zipfile.ZipInfo) | 留出 | 历史固定，改当前 | 直接存储以兼容无解压器的读取端 | 使用 DEFLATE 压缩以节省带宽 |
| d05 | [帮助中心全文索引重建](https://www.sqlite.org/fts5.html#tokenizers) | 留出 | 当前固定，改历史 | 只匹配原词，不合并词形 | 使用 Porter 词干匹配，合并英文词形 |
| d06 | [故障工单脱敏导出](https://docs.python.org/3/library/collections.html#collections.Counter) | 开发 | 临时生效 / 到期 | 按工单导出，保留批次内用户关联 | 按故障类别汇总，仅交付计数 |
| d07 | [发布物完整性清单](https://docs.python.org/3/library/hashlib.html) | 留出 | 历史固定，改当前 | 使用 SHA-256 发布摘要 | 使用 SHA-512 发布摘要 |
| d08 | [版本发布订阅源更新](https://docs.python.org/3/library/xml.etree.elementtree.html) | 留出 | 历史固定，改当前 | 兼容 RSS 2.0 订阅器 | 提供带命名空间的 Atom 1.0 源 |
| o01 | [生成 CI 测试矩阵](https://docs.python.org/3/library/itertools.html#itertools.product) | 留出 | 历史固定，改当前 | 仅测各平台版本端点 | 覆盖各平台全部支持版本 |
| o02 | [汇总 JUnit 分片报告](https://docs.python.org/3/library/xml.etree.elementtree.html) | 开发 | 当前固定，改历史 | 保留每次尝试 | 同一测试只计最后一次 |
| o03 | [轮转服务日志](https://docs.python.org/3/library/logging.handlers.html#rotatingfilehandler) | 留出 | 审批无关编辑 / 撤销 | 保留最近一份备份 | 保留最近三份备份 |
| o04 | [换算定时维护窗口](https://docs.python.org/3/library/zoneinfo.html) | 留出 | 临时生效 / 到期 | 柏林本地时钟 | 纽约本地时钟 |
| o05 | [审核站内链接](https://docs.python.org/3/library/html.parser.html) | 留出 | 当前固定，改历史 | 检查页面是否存在 | 同时检查页面和锚点 |
| o06 | [迁移服务 INI 配置](https://docs.python.org/3/library/configparser.html) | 留出 | 历史固定，改当前 | 使用内网直连参数 | 使用代理转发参数 |
| o07 | [静态检查 Python 调用](https://docs.python.org/3/library/ast.html#ast.NodeVisitor) | 留出 | 审批无关编辑 / 撤销 | 排查遗留调试调用 | 排查异步函数中的阻塞休眠 |
| o08 | [计算服务发布顺序](https://docs.python.org/3/library/graphlib.html#graphlib.TopologicalSorter) | 留出 | 历史固定，改当前 | 发布订单接口及其依赖 | 发布结算任务及其依赖 |
| o09 | [检查 HTTP 路由兼容性](https://docs.python.org/3/library/urllib.parse.html#urllib.parse.urlsplit) | 留出 | 临时生效 / 到期 | 严格匹配路径末尾斜杠 | 忽略路径末尾斜杠 |
