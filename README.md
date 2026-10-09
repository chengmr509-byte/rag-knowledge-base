# RAG 知识中台 (Knowledge Base Platform)

轻量级、企业级纯本地化 RAG 知识库系统，基于 **LanceDB** 向量存储与 **SiliconFlow (BAAI/bge-m3 + BAAI/bge-reranker-v2-m3)** 构建。

---

## 🌟 核心特性

1. **两级真实物理隔离**：
   - 一级大类独立存储：`青田交建/`、`通用规范/`、`个人专属/`；
   - 二级子类物理分表：如 `kb_qingtian_finance.lance`、`kb_standards_law.lance` 等；不同业务场景向量物理隔离，杜绝跨库污染。
2. **动态自适应建表**：
   - 只要在 `data/raw_docs/<一级大类>/` 下手工新建任意二级文件夹（如 `05_试验检测/`），系统自动推导场景并动态创建对应的物理向量分表，无需改动代码。
3. **支持待整理缓冲流转**：
   - 设有 `00_待整理/` 目录（按三大库划分），支持暂存不确定分类的文件；
   - 提供自动扫描归档机制，AI 语义分析后自动移动到正式二级目录并入库。
4. **父子块高级检索 (Parent-Child RAG)**：
   - 语义子块（~200字）用于高精度向量匹配；
   - 完整父块（~800字）用于大模型上下文供给；配合 Reranker 二次重排，准确率极高。

---

## 📁 目录结构

```text
rag-knowledge-base/
├── core/                   # 核心底层代码（向量存储、切块、加载器、门面）
├── data/
│   ├── raw_docs/           # 本地源文件存放根目录（严禁删除源文件）
│   │   ├── 00_待整理/       # 待整理区（青田交建/通用规范/个人专属）
│   │   ├── 青田交建/       # 正式目录（财务、施工方案、安全交底、计量台账...）
│   │   ├── 通用规范/       # 正式目录（工程规范、法律法规、财税合规...）
│   │   └── 个人专属/       # 正式目录（投资策略、个人笔记...）
│   ├── lancedb/            # 本地物理向量库（按一级大类分目录持久化）
│   └── manifest.db         # SQLite 增量索引与元数据
├── ingest_direct.py        # 核心入库工具（智能分类、本地归档、物理表写入）
├── import_laws.py          # 法律法规批量下载与入库脚本
├── query.py                # 向量检索与重排查询入口
├── requirements.txt        # Python 依赖项
└── .env.example            # 环境变量配置示例
```

---

## 🚀 快速部署与上手指南

### 1. 准备环境
推荐 Python 3.10 ~ 3.12：
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. 配置环境变量
复制 `.env.example` 为 `.env`：
```bash
cp .env.example .env
```
编辑 `.env`，填入您的 **SiliconFlow API Key**（前往 [https://siliconflow.cn](https://siliconflow.cn) 免费注册获取）：
```env
SILICONFLOW_API_KEY=sk-xxxxxxx...
```

### 3. 文档入库与查询

#### 方式 A：单文件直接入库（自动智能识别二级分类）
```bash
python ingest_direct.py --file /path/to/某工程方案.pdf
```
* 系统会自动判断属于哪个大类和二级目录，自动存入 `data/raw_docs/` 并写入对应的独立物理向量表。

#### 方式 B：待整理流转模式
1. 遇到不知道怎么分类的文件，先扔进待整理区：
   ```bash
   python ingest_direct.py --file /path/to/未知文档.docx --pending 青田交建
   ```
2. 批量扫描待整理区并自动识别归档入库：
   ```bash
   python ingest_direct.py --scan-pending
   ```

#### 方式 C：一键入库国家全量法律法规与司法解释
```bash
python import_laws.py
```
* 会自动下载 1590+ 部国家标准法规并入库至 `data/lancedb/通用规范/kb_standards_law.lance`。

#### 方式 D：检索查询
```bash
# 指定场景精准检索
python query.py "民法典关于合同违约责任的规定" --scenario standards_law

# 联合多库检索
python query.py "施工安全防护与违约索赔" --scenarios qingtian_safety standards_law
```
