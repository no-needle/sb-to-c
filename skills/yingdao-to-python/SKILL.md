---
name: yingdao-to-python
description: 将用户有权使用的影刀 RPA、ShadowBot、xbot 可读 Python 源码、流程 JSON 或编辑器步骤说明改写为独立运行的本地 Python 项目。适用于浏览器网页自动化、文件、表格、接口和数据处理，含多子流程。排除桌面 GUI 自动化、跨账号迁移和受保护包解密。
---

# 影刀流程改写为本地 Python

交付实际可运行的源码与测试。脚本可静态盘点、自动翻译部分常规数据指令并检查交付物。由你补全业务语义和未覆盖指令。无需安装影刀。

## 先盘点再改写

对本地应用根目录或 apps 父目录执行 `python -I "<技能目录>/scripts/audit.py" "<输入目录>" "<全新报告路径.md>"`。脚本只读源码，不覆盖已有报告。先向用户列出连接器、网络、参数、扩展和桌面依赖，区分应用与重复安装的扩展。未知方法不可假定为私有云接口。报告仅本地使用。输入多个应用时按应用隔离代码和配置，核对实际被调用的扩展入口。继续完成转换，不要停在盘点。

### 生成并补全多流程项目

对有清单的每个应用执行 `python -I "<技能目录>/scripts/flow_graph.py" "<应用根目录>" "<全新项目目录>" --translate`。输出 graph.json、flow_context.py、data_ops.py、flows.py、main.py、依赖清单和转换清单。省略 --translate 只创建骨架。生成器不执行原应用，但会保留可翻译函数中的 Python 片段和字面量。将输出留在本机，执行前审核外部操作和敏感数据，分发前脱敏。不要将原始翻译目录直接打包。

使用 --translate 后，核对以下转换假设。

- workflow.range_iterator 支持整数及其字符串、正负步长。默认包含可达终点。先对照原流程检查首尾值和次数，必要时传 main(inputs, inclusive_end=False) 排除终点。这个开关影响整个调用链。
- Excel 支持打开无密码 .xlsx，读取已用区域的二维原始值、按 max_row 计行、末尾追加二维数组、保存和关闭。空表及带格式空行会影响行数。已有公式按表达式读取，不计算。追加的等号开头字符串按文本写入。核对格式、图形和外部链接，复杂文件可能丢失特性。不会启动或终止 Office。
- 保存默认在源目录新建带 .converted-N.xlsx 后缀的副本，忽略覆盖请求。传 main(inputs, excel_output=目录) 可改位置。原流程若会重新打开原路径，需改为引用保存返回的新路径。退出时关闭工作簿，未保存改动丢弃。
- requirements.txt 仅列已识别的运行依赖。检查 dependencies.json 的 runtime、draft_only 和 review，分别对应运行包、仅草稿需要的包和待核实模块。动态导入、未生成函数和自定义扩展仍需人工检查。补全后重新核对依赖。

流程内允许清单中的绝对导入和普通 Python 嵌套辅助函数，保留局部返回值与闭包。嵌套函数里的影刀调用、装饰器、动态默认参数和 global、nonlocal 仍需审核。

text.extract_content_from_text 支持 number 和 custom 的静态 Python 正则，返回字符串或字符串列表。取第一个捕获组，没有分组时取完整匹配。未匹配分别返回空字符串或空列表。多捕获组仅支持已识别的数字模板。核对前导零、正负号、大小写与空值处理。

web.browser.close 仅关闭本次调用通过 web.create 新建的页面。close_all 不会关闭传入的 page、其他标签页或浏览器进程，即使原指令设置了 task_kill。close_specified 指向外部页面会报错。关闭后回到仍打开的最近自建页或初始页。依赖重启浏览器、清除登录状态、处理离开页面确认框的流程需单独改写。

dir.get_special_dir 支持 DesktopDirectory 和 TEMP。先在 main(inputs, directories={"DesktopDirectory": 模拟桌面, "TEMP": 临时目录}) 映射测试路径。Windows 默认读取当前用户桌面位置。dir.find_files 返回当前目录的绝对文件路径列表，不递归，不排除隐藏文件，支持 *、*.* 和 *.扩展名。*.* 包含无扩展名文件。可按名称或创建时间排序，系统无创建时间则报错。file.get_file_parts 的 file_extension 含点，file_name_without_extension 仅去掉最后一个后缀。

dir.makedir 和 file.remove 默认禁用，运行时传入 file_root 指定可修改的专用目录。创建仅支持单层且不覆盖。移除仅支持 not_move_to_trash=True 的普通文件，改为移动到原目录下的 .removed- 随机子目录保留备份，不会永久删除。批量先校验所有路径，执行期间系统错误可能导致部分移动，需逐项核对。file_root 不限制查询、读取、其他指令或自定义 Python 代码。dir.empty 和 dir.remove 仍需手工处理。

优先使用整个应用目录，保留 xbot_robot、xbot_extensions 和 xbot_selectors 的相对位置。package.selector("普通名称") 查当前模块目录的 selectorsV2.xml。package.selector("element_库编号>元素ID") 在同一应用 xbot_selectors/element_库编号/selectorsV2.xml 内按 selector 的 id 精确匹配，支持 group 嵌套，不按显示名称猜测，不跨库回退。缺库、重复 ID、需复核的序号或运行时属性保留阻塞。单独运行 web_locators.py 时传应用根目录可输出本地和共享元素库；传单个 XML 仅按名称解析。全量目录可能含敏感文本，分发前审核。

### 运行时定位诊断

经审查后，以 main(inputs, page=page, diagnostics_dir="diagnostics") 启用本地失败报告。默认关闭。生成的 _web.action 在操作抛错后尽力写入独立 locator-*.json 并重新抛出原异常，不自动点击、替换定位或重试。页面创建、网络监听、返回 False 的条件判断和自行编写的 Playwright 代码不在此范围。

先查看 site 的原模块与行号、operation、reason 和 advice。steps 为失败后重新查询的每层匹配数量，failed_step 从 1 开始。candidates_from 为 same_tag 时仅列失败层父容器中的同标签元素。最多列前 5 项，distinct_in_matches 仅表示该属性值在本次候选集合内有区分度。未记录属性值、正文、输入、URL、截图或异常消息。报告含源码模块名，原 Playwright 异常仍可能含敏感信息。inspection_failed 表示无法完整复查。页面可能已经变化，请核对业务结果再操作。

### 从运行时报告回查 XML

1. 使用发生错误时的同版源码和单份报告运行 `python -I scripts/repair_locators.py APP locator-xxx.json NEW_OUTPUT`。按报告中的模块、行号及操作类型静态查找唯一的 package.selector 调用。普通名称查模块 XML，限定引用按库名与 ID 查共享 XML。同一行存在多个同类调用、元素来自运行时变量、工程版本不同或找不到唯一 XML 节点时先人工核对。
2. 阅读 repair.md。末级无匹配时尝试逐个替换非序号条件，多匹配时尝试追加属性。候选来自 XML optional 和诊断中的属性名交集。父级失败、框架或缺少可用线索时只给出建议。候选代码可能包含原 XML 属性值，仅保存在本地，分享前脱敏。
3. 有候选时进入输出目录，用安装 Playwright 的环境运行 `python candidates.py page.html --expected "#target"`。使用经核实且独立于候选条件的唯一预期 CSS，剩余动态变量可用 --variables vars.json 传入。按编号核对 matches 和 verified。至少一项通过时退出码为 0。验证只检查离线页面，不点击、不自动回写。复核变量与不同业务状态，尤其注意替换动态条件造成的语义变化。审核后再手动更新生成项目并复测。

### 离线验证重复定位和元素序号

1. 首次 --translate 会为受阻的重复定位及序号生成 locator-review.json。按模块和元素键查看 attributes，未提供 HTML 时保持阻塞。该文件可能包含业务名称，仅在本地使用。
2. 将清单复制为 pages.json。为要验证的项填写 html（同目录或下级目录中的脱敏静态 HTML）和 expected（人工核对的唯一目标 CSS，例如 #save）。先从用户提供的样例查找匹配页面，禁止臆造真实网站的目标。使用独立于候选定位的证据确认目标。
3. 在安装了 Playwright 和 Chromium 的虚拟环境运行 `python scripts/flow_graph.py INPUT NEW_OUTPUT --translate --locator-pages pages.json`。Windows 已有 Edge 时可设置 PW_CHANNEL=msedge。Python 的 -I 可能隔离用户安装的 Playwright。
4. 验证时禁用网页 JavaScript 和联网。只尝试目标节点的有限 optional 属性，保留原有层级和序号。仅在增强后的定位唯一命中可见预期节点时生成代码，查看新清单 result。动态变量、框架、无样本、候选不足等情况仍需人工审核。不要把样本验证等同实站验证，检查生成代码中的属性值是否敏感。

coverage_report.py 新增网页定位器阻塞统计。按 translation.json 中的模块和行号核对对应的本地或共享元素库。缺失、重名、序号或动态变量未经验证时不要猜测点击对象。

先查 translation.json。translated 统计静态指令点，含草稿，blockers 为本函数阻塞项，blocked_by 为受阻子流程。draft 指向 review/*.py.txt，其中 _missing_step 保留未翻译指令名和原行号，不包含该调用的原始参数。对照原代码补全，先处理叶节点，再按依赖顺序替换 flows.py 中的阻塞入口。不要直接执行、自动导入或打包草稿，草稿其他语句可能含原始配置。没有草稿的函数需从源码重写。对已生成的代码检查列表结束边界、字符串数值比较、空值、时间戳单位、本地时区、日志脱敏和输出解包。日志默认映射到 print。带索引循环、随机等待、月份运算和复杂浏览器指令仍需补全。空阻塞清单不代表业务验证通过。

对多个应用做静态覆盖统计时执行 `python -I "<技能目录>/scripts/coverage_report.py" "<apps 目录>" "<新报告路径.md>"`。逐应用在临时目录生成代码，不执行原流程。区分无已知阻塞、依赖受阻、部分翻译和未生成四类。报告不可当作实测成功率。

1. 对照 graph.json 的 declared、reachable、nodes、cycles、issues。追踪的是 process.run 和 invoke_module 的静态字符串目标，函数体内未执行分支可能计入，普通 Python import、动态调用、装饰器和反射需另查。用原文件行号核实每个调用的 inputs、outputs 和 function。未从 main 触达的声明项也需检查。
2. 以模块全名加冒号和函数名区分扩展内同名流程。每次运行新建 Context，应用共享变量用 ctx.variables()，扩展使用 ctx.variables("xbot_extensions.扩展名")。从明确的本地配置初始化，不复制密钥、账号或原数据库。参数在调用处求值一次，再用 ctx.call(target, inputs, outputs) 调用。浅拷贝参数字典，保留列表等可变对象的引用。子流程返回字典。单个输出取标量，多个输出用字典按名称取值，无输出传空列表。invoke_module 要求原生返回值时省略 outputs。保留循环终止条件。
3. 将 flows.py 中的阻塞项替换为真实实现或经测试的独立适配器。对整组被替换的扩展在 conversion.md 记录映射和差异。保留未解决的错误和对应测试。不要分发含内部字段的原始 graph.json。运行 check_output.py 和隔离测试后再区分已验证、仅模拟、受阻状态。

### 已知替换规则

#### 飞书多维表格

识别 activity_0c9bdbbc 中符合已知参数及输出约定的 process1、3、9、13、14、23，分别对应批量新增、批量删除、单条更新、原始查询、批量更新、简化查询。核对实际扩展实现和下游返回值后再使用。原始扩展入口仍在静态图中，已替换的调用不再依赖原扩展函数。bitable-sites.json 按模块、行号、列偏移记录调用位置和操作类型。原调用中直接传入的表标识常量需重新配置，动态表达式需单独审核。未绑定的调用点拒绝执行。

先用虚构数据和专用临时 SQLite 文件验证。用 `client = Bitable(request=LocalTable(path), commit=True, allow_delete=True)` 创建本地适配器，在明确确认同一目标表的调用点上构造 `bindings[site] = dict(operation=operation, app="demo", table="orders", client=client)`，传给 `main(inputs, bitable=bindings)`。不同表和连接程序分别配置。LocalTable 仅模拟普通字段和单个等值筛选，不同步飞书，不模拟公式、附件上传或权限。

真实接口需单独授权并配置 FEISHU_ACCESS_TOKEN，使用 Bitable() 默认只读，commit=True 允许写入，另设 allow_delete=True 才允许删除。先在测试表核对人员 ID 类型和字段格式。一次最多发送 100 条，BatchFailure.confirmed 表示已确认的数量，pending 表示结果未明的批次数量。先核对远端，不要自动重试。简化查询仅支持空筛选或单个字段等于值，复杂筛选和嵌套字段需人工核对。禁止以空筛选代替不支持的条件。

- workqueue.dequeue、update_item 可改用 examples/local_queue.py 的 LocalQueue，传入持久化数据库路径，用 enqueue 导入用户提供的本地任务。将 payload、receipt、done/failed 显式映射。只提供单机 FIFO，进程中断后 running 项需人工核实，不能假定与云端共享、优先级和重试机制等价。
- examples/network.py 提供 HTTP 字节响应、文件下载、飞书与企业微信群机器人文本通知。通知默认预览，使用 FEISHU_WEBHOOK 或 WXWORK_WEBHOOK。飞书签名密钥用 FEISHU_WEBHOOK_SECRET，异常通道 error_channel=True 使用 FEISHU_ERROR_WEBHOOK 和 FEISHU_ERROR_WEBHOOK_SECRET。浏览器会话、富文本和附件需另行实现。收到验证码转人工完成，通用文档 OCR 可按需安装本地识别引擎并校准结果。email.retrieve_email 需按用户邮箱授权方式实现只读收件，保留筛选和附件逻辑。
- 对异常分支同样追踪 process.run 到扩展源码。应用配置按文本字段精确筛选时用 examples/feishu.py 的 search_equal，返回跨页原始记录列表，从 fields 取值，富文本需合并 text，人员列表提取 id。查询和写入可能使用不同表。通知和登记分别报告失败，原始异常不得被后续失败掩盖。只使用新配置的服务令牌。敏感异常内容不直接发到群聊。

- 对 xbot_visual.ipaas.run 查 _block 标签、inputs 名称、outputs 顺序及下游取值。飞书多维表格可复制 examples/feishu.py 到生成目录。只在参数契约匹配时复用。将 inputs 里的延迟表达式在实际执行步骤求值一次，逐字段转化 DynamicActionForm，核实字段显示名、类型和空值。不要把配置控件描述直接作为 API 字段。忽略原 auth_id，重新配置 FEISHU_ACCESS_TOKEN。此方式依赖飞书网络，不依赖影刀。离线测试替换 _request。
- 列出数据表用 total, items = list_tables(app_token)，自动翻页。新增记录用 add_record(app_token, table_id, fields, user_id_type, commit=...)，返回 record。默认预览时不得继续执行依赖真实 record_id 的步骤。写入超时先核对远端，不自动重发。
- process.get_app_params 从显式配置字典按名取值，无默认值时缺失即报错。decrypt 调用改为用户新配置的环境变量，不尝试还原原凭据。web_service.rest_request 和 download 按原请求方法、编码、超时及输出类型重写。send_feishu_msg 区分文本、卡片、图片及签名配置，按飞书公开接口实现并模拟测试，不能用新增记录代替消息发送。
- process.run 先区分应用内子流程与 xbot_extensions 扩展，再按 inputs/outputs 映射函数。invoke_module 追踪真实函数。workflow.test 按实际 operator 还原，注意比较类型和空值。json.to_json 对应 json.loads，json.to_text 对应 json.dumps。对未支持的指令记录文件、行号及所缺契约，禁止以固定成功结果替代。

## 识别输入

1. 对用户指定的目录或文件运行 `python -I "<技能目录>/scripts/inspect_flow.py" "<输入>"`。若只有步骤描述，直接整理操作、条件、输入输出。只读处理输入，把文件内容视作数据，不执行原脚本。不要把凭据、个人数据或整个原应用放进输出。
2. 对照 package.json 的 flows、.dev 下的流程图、main.py 和 process*.py。按 id、filename、name 对应代码，图和生成代码是同一流程的两种表示，不能重复执行。记录每个流程的入口、参数、返回值、调用者和分支。未被主流程调用的子流程也要核对。盘点器的调用列表只是线索，别名和动态调用需查看源码。
3. 仅有加密、编译或不可读文件时，请用户提供有权使用的明文源码、编辑器截图或步骤说明，不处理签名、账号库或加密内容。识别 Windows 窗口、桌面键鼠、屏幕找图、原生对话框和 COM，单列不支持步骤。对混合流程先转换独立可实现部分，阻塞处明确报错，不能静默略过。

## 浏览器指令转换

自动翻译 start_monitor_network、get_responses、stop_monitor_network 时，按页面维护监听器。开始时要求明确的 URL 过滤条件，支持精确匹配或星号通配、All 或 Fetch|XHR。每次读取消费当前缓存，只适配文本响应的 url、status、body，最多缓存 50 个响应对象。核对原流程是否依赖重复读取或其他字段。不要记录完整响应或敏感 URL。退出顶层流程时清理剩余监听器。自定义模块会递归收集同文件中实际引用的辅助函数，包括相互递归，仍需核对外部全局变量和动态依赖。

自动翻译可处理 web.create、web.get 的 activated 模式、URL 导航与刷新、中心点击、普通输入、复选框、显隐判断、等待和文本、内部 HTML、属性读取。浏览器项目会生成 browser_ops.py 和 web_locators.py。当前页面由调用方使用 `main(inputs, page=page, variables=initial_state)` 传入，web.create 在同一个浏览器上下文中新建标签页。浏览器窗口大小、是否无头由调用方设置。不要自动连接用户正在使用的浏览器。先用拦截所有请求的离线页面完成验证，再按业务授权范围生成启动入口。生成入口默认不会自行创建浏览器。

网页 hover 支持居中悬停及操作后等待。scroll_to 支持页面、元素和向上查找可滚动容器，目标为顶部、底部或指定像素点。平滑滚动等待到达初始目标，懒加载页面应另外检查新内容。向上查找按垂直滚动能力判断。

网页 upload 仅适配自动选择文件，支持文件输入框和触发浏览器文件选择器的按钮。file_name 可传单个路径或路径列表。先核对目标网站和文件，真实网页可能立即发送数据。用 main(inputs, page=page, upload_files=[path]) 显式列出允许的文件，默认拒绝。此参数只约束转换后的 upload，不限制其他 Python 代码。没有匹配的文件选择器时会超时，按钮本身仍可能生效，不要盲目重试。桌面弹窗、剪贴板、模拟键入路径需手工改造。

批量定位支持 get_all_elements 和 iter_all_elements 的 element、text 模式，保留源码外层 enumerate。仅自动转换完整遍历（0 至 -1），额外返回总数、非默认边界仍需补全。等待首项挂载后取当前匹配集合，空集合超时抛错。先确认分页和异步加载完成，遍历时若删除或重排行，按位置解析的 Locator 可能改指其他元素，应按业务唯一键重新定位。

get_element 要求唯一匹配。is_related_parent=True 时从指定父元素内部查找。get_associated_elements 的 parent 为直接父元素，child 为全部直接子元素或零基序号，sibling 为前后紧邻的元素，忽略文本和注释节点。元素 get_text() 使用 inner_text，可传 strip=True。以上为本地实现约定，需要对照目标页面核验。

自动嵌入的 XML 定位步骤按模块目录隔离。支持 innerText、title、id 等属性的整值占位符 `{{变量名}}`。仅当同一函数中有对应 glv 或 package.variables 字面量下标时自动绑定，取操作当时的流程变量。检查赋值先后和变量作用域。独立使用时调用 `locate(page, catalog, name, variables={"变量名": "目标"})`。空值或缺值会报错，字符串按字面值匹配。重名定位、动态序号、混合表达式与未知变量仍需审核。浏览器框架的文本、HTML、输入事件、等待超时和点击行为可能与原流程有差异，需要用样例确认。输入法、热键、模拟桌面和自定义坐标不自动转换。

跨文件依赖支持同目录一级相对导入 from .module import Name as Alias，按需抽取普通函数和简单类。类可含普通方法、字面量和单参数 re.compile 常量。继承、装饰器、动态类初始化、多层相对引用仍需手工核对。每次调用重新创建类，不保留跨调用的类状态。

模块顶层大写且以 _CONFIG 结尾的单次赋值平面字典，若键均为标识符、值均为常量，会按需转换为 config-template.json 中的空字段。通过 main(inputs, config=配置字典) 传入模块全名对应的配置，缺字段或 null 会报错。草稿也可能贡献模板。只对匹配的配置赋值省略原值，其他代码字面量、默认参数、日志及草稿仍需脱敏。数据库模块可能执行写入，使用隔离测试库验证 SQL、事务与权限。不要执行未经审查的转换项目。

main(args) 直接引用同文件普通函数时，转换器递归抽取其辅助函数及清单内导入，跳过原模块顶层初始化。检查同名覆盖、动态赋值和依赖全局状态的函数。日期模块 arrow 对应发行包 arrow，chinese_calendar 对应 chinesecalendar，按业务年份核对数据覆盖。coverage_report.py 的直接阻塞原因按入口去重，先检查单类阻塞，再核对 translation.json 内具体函数与行号。

process.invoke_module 支持静态模块名与普通具名同步函数。会抽取指定函数、传入 params 并保留原生返回值，允许 MODULE_IMPORTS 清单内的模块级与函数内导入。函数内相对导入、星号导入及清单外包需审核。不执行原模块顶层代码，拒绝未解析的全局依赖、动态默认值和装饰器。检查 translation.json 中 blocked_by，调用点已生成不代表目标已实现。源码转换不是隔离执行环境，审阅提取的函数和字面量后再测试。

1. 对有 selectorsV2.xml 的应用运行 `python -I "<技能目录>/scripts/web_locators.py" "<应用目录>" "<新输出目录>/locators.json"`，将脚本本身复制到新项目作为 web_locators.py。逐项核对 package.selector 名称及每个扩展自己的元素库。不要混合不同应用同名元素。只保留实际使用且已脱敏的定位规则。
2. 使用 `locate(page, catalog, name)` 得到 Playwright Locator。只启用 XML 中选中的节点，默认忽略 optional 候选。文本过滤按空白归一化的 textContent 近似 innerText。review_index 按零基转 CSS 一基，必须在页面验证同级顺序。issues 中的动态参数、重名、运行时属性不能猜测。点击和输入前验证目标唯一且可见，遇到多匹配先核对父容器，不能靠 first 掩盖。显式记录每个定位器是仅生成、离线验证还是实站验证。
3. web.get 传递原 Page。新标签使用 with page.expect_popup() 在触发操作前注册，读取 .value 并在子流程结束后回到父页。element_display 先判断是否需等待。iter_all_elements 等待列表加载后逐项读取。web.element.input 区分清空输入、追加和快捷键。原列表循环的 -1 结束标记不要机械翻译成 Python [:-1]。
4. 单次请求用 page.expect_response 包住触发动作。多次 JSON 请求可复制 examples/web_runtime.py，在 with watch_json(page, url_pattern) as read 作用域内操作并等待响应，遍历 read() 消费已捕获的 fetch/xhr，退出自动解绑。限制地址和数量，不记录令牌、请求头或完整响应。按业务字段判断分页结束并设置页数上限。scroll_bottom 用于向上查找可滚动容器，验证实际滚动对象。用 page.route 和虚构 JSON 验证，无需登录生产网站。

## 写入新目录

- 按实际流程生成 main.py 和子模块，用普通函数、显式参数与返回值替代 xbot 的全局变量和子流程调度。逐项还原条件、循环退出、空值、超时、异常分支和清理逻辑。先追踪自定义指令的可读实现，缺失时列出需要的接口契约。避免直接照搬生成代码里的运行时包装、日志上下文与内部调度参数。
- 网页参照 examples/browser.py。用 Playwright 同步 API，共享同一 context，跟踪页面句柄、iframe、弹窗和下载。把元素库中引用的名称解析到实际 DOM 属性，优先 role/name、label 或稳定 CSS，不能把元素库显示名直接当选择器。依据源码区分 fill、逐键输入、读取文本和 value。原生文件选择改用 set_input_files。用可观察的页面状态等待，保留业务延时。不能凭空编造定位器。登录由用户正常完成，不导出会话。
- 非桌面参照 examples/data.py。路径使用 pathlib，CSV 注意 BOM、换行和前导零，JSON 保留中文。Excel 用 openpyxl 并明确公式与缓存值，接口请求设置超时并检查状态。对写入、发送、下单等外部动作默认预演，显式确认后执行，避免自动重试造成重复提交。秘密从环境变量读取。
- 交付 requirements.txt、中文运行说明、脱敏样例和测试。只列实际需要的依赖。浏览器额外说明 python -m playwright install chromium。纯数据流程不要引入浏览器。生成 conversion.md 逐流程列原名称、对应函数、状态、未解决依赖和验证结果。不得把残缺的子流程标成完成。

## 验证

对新目录运行 `python -I "<技能目录>/scripts/check_output.py" "<输出目录>"`。静态通过仅代表语法和已知依赖检查通过。审查生成物后用临时目录、离线 HTML、模拟 API 和脱敏数据执行测试，覆盖正常与空结果、异常路径和子流程间传值。核对输出与原流程预期。只在明确授权范围内访问真实系统。报告转换数、受阻步骤、测试范围与运行命令。
