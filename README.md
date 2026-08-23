# AstrBot 消息撤回插件

群聊中发送裸文本 `撤回`，可撤回引用的 Bot 消息；不引用时，撤回当前群运行时缓存中的最新 Bot 消息。成功时不发送额外文本。

## 安装

1. 通过 AstrBot 插件管理安装或将本目录放入 AstrBot 的插件目录。
2. 在 AstrBot WebUI 启用或重载插件。
3. 确认目标 QQ 适配器为 `aiocqhttp`，并使用 NapCat。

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
- **直接撤回**：在群内只发送 `撤回`，插件直接读取当前群、当前 Bot 实例的运行时缓存并撤回其中记录的最新 Bot 消息；不会在该命令中查询群历史。

缓存会在 AstrBot 向该群发送消息后更新。当前群没有缓存记录时，插件返回“未找到当前群可撤回的 Bot 消息。”；不会查询群历史或删除其他群的消息。

## 限制

- Bot 本身必须拥有群内撤回权限，且消息仍处于协议端允许的撤回时限内。
- 最新消息缓存仅保存在插件进程内，并按平台实例、Bot 账号和群号隔离。插件重载后缓存为空，须等待 Bot 在该群再次发送消息并完成缓存更新后才能直接撤回。
- `get_group_msg_history` 是 NapCat 的扩展接口，仅用于 Bot 消息发送后的缓存更新。缓存刷新固定使用 `message_seq=0`；失败时保留已有缓存，不对 Lagrange.OneBot 或其他参数形态重试。纯 OneBot 11 标准只定义 `delete_msg`。

## 参考

- [AstrBot 插件开发](https://docs.astrbot.app/dev/star/plugin-new.html)
- [AstrBot 插件配置](https://docs.astrbot.app/dev/star/guides/plugin-config.html)
- [NapCat `get_group_msg_history`](https://napcat.apifox.cn/226657401e0)
- [OneBot 11 `delete_msg`](https://github.com/botuniverse/onebot-11/blob/master/api/public.md)
