# AstrBot 消息撤回插件

群聊中发送裸文本 `撤回`，可撤回引用的 Bot 消息；不引用时，撤回当前群近期历史中的最新 Bot 消息。成功时不发送额外文本。

## 安装

1. 通过 AstrBot 插件管理安装或将本目录放入 AstrBot 的插件目录。
2. 在 AstrBot WebUI 启用或重载插件。
3. 确认目标 QQ 适配器为 `aiocqhttp`，并使用 NapCat 或 Lagrange.OneBot。

运行版本：AstrBot `>=4.26.5,<5`。

## 权限

以下任一身份可执行撤回：

- AstrBot 管理员；
- QQ 群主；
- QQ 群管理员；
- `whitelist_ids` 配置中的 QQ 号。

普通成员会收到权限提示，且不会调用 OneBot 删除接口。

## 配置

在插件配置中填写额外允许撤回的 QQ 号。建议按字符串录入：

```json
{
  "whitelist_ids": ["123456789"]
}
```

空列表不授予额外权限。群主、群管理员和 AstrBot 管理员无需配置。

## 用法

- **引用撤回**：引用一条 Bot 发送的消息后，只发送 `撤回`。
- **直接撤回**：在群内只发送 `撤回`，插件从近期 100 条群历史中选择最新的 Bot 消息。

引用非 Bot 消息、缺少被引用消息的发送者信息或消息 ID 非法时，插件会拒绝操作。直接撤回优先读取群历史；历史接口不可用时，仅可使用本进程运行期间缓存的最新 Bot 消息。

## 限制

- Bot 本身必须拥有群内撤回权限，且消息仍处于协议端允许的撤回时限内。
- 最新消息缓存仅保存在进程内。插件重载后，直接撤回会重新读取近期群历史；早于该窗口的 Bot 消息不会被自动找到。
- `get_group_msg_history` 是 NapCat 和 Lagrange.OneBot 的扩展接口；纯 OneBot 11 标准只定义 `delete_msg`。

## 参考

- [AstrBot 插件开发](https://docs.astrbot.app/dev/star/plugin-new.html)
- [AstrBot 插件配置](https://docs.astrbot.app/dev/star/guides/plugin-config.html)
- [NapCat `get_group_msg_history`](https://napcat.apifox.cn/226657401e0)
- [Lagrange.OneBot `get_group_msg_history`](https://lagrange-onebot.apifox.cn/236981748e0)
- [OneBot 11 `delete_msg`](https://github.com/botuniverse/onebot-11/blob/master/api/public.md)
