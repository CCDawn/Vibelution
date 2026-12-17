# pa-patrol-dead-code

- 删除 `core/web/services/personal_assistant_patrol_service.py` 中 `_merged_wake_message` 末尾 645 行无条件 `return message, consumed_ids` 之后的 16 行不可达旧实现（旧版按摘要渲染的遗留代码块，其尾部 `return message` 与函数声明的元组返回类型不符）；活代码与导入原样保留，无可达行为变化。
