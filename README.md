# 油墨研磨配色台（inkgrind）

**所属领域**：应用开发 · 全栈  
**端口**：13511  

研磨批次以看板四列流转：研磨中 → 待色样比对 → 已锁定配方 → 可调度。主界面为 Kanban 卡片 + 右侧详情抽屉（非侧栏向导、非 MES 大表）。

## 技术栈

- 后端：FastAPI，扁平模块 `lot_board.py`、`kettle_ops.py`、`color_lab.py`、`viscosity_desk.py`、`dispatch_desk.py`、`wash_gate.py`、`auth_session.py`、`sqlite_boot.py`
- 前端：Vue 3（CDN）+ 暖色油墨主题
- 数据：SQLite 文件库 + `fixtures/seed_board.json`

## 登录

- 研磨操作者：`mixer01` / `mixer01`（role=operator，无出料权限）
- 出料员：`releaser01` / `releaser01`（role=releaser，具备正式出料/落双戳权限）

## 出料双戳口径（inkgrind-09 · R09）

- 出料（已锁定配方 → 可调度）须细度戳、粘度戳同时为过且双戳落账，过账在单条
  `BEGIN IMMEDIATE` 事务内完成「双戳校验 → 正式出料记账 → 移栏/置可调度」。
- 缺任一戳：正式出料行零增，仅留一张影子待验单（逐格记录两戳实况，抽屉不显示双戳已齐）；
  双戳齐套后再次出料，影子单原子升正、标记 promoted，禁止细度走正式账、粘度留影子单的混合账。
- 关键端点：`/api/lots/{id}/release-stamp`、`/api/viscosity/lot/{id}/stamp-status`、
  `/api/dispatch/queue`（入队硬校验双戳）。
- 并发脚本：`python -I race_ig_f09_stamp_duel.py --case {viscosity|fineness|both|complete}`。

## 本地开发

```bash
cd projects/33-inkgrind
pip install -r requirements.txt
uvicorn backend.main:app --reload --port 13511
```

浏览器打开 http://127.0.0.1:13719

## 测试

```bash
pytest -q
```

## 容器

```bash
docker compose up -d --build
```

服务监听 http://localhost:13511

## 裁切口

见 [CUTS.md](./CUTS.md)。