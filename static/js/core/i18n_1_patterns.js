// Файл: static/js/core/i18n_1_patterns.js
// Модуль 1: Динамические шаблонные правила (RegExp) — все 3 языка рядом: [RegExp_RU, EN, ZH].

window.I18nRegistry.registerPatterns([
  [
    /✅ 🦆 Самопроверка запроса в DuckDB: (\d+) из (\d+) целевых строк в «([^»]+)» формируются автоматически!/g,
    "✅ 🦆 DuckDB Self-Check: $1 of $2 target rows in '$3' are produced automatically!",
    "✅ 🦆 DuckDB 自检：表 '$3' 中的 $1 / $2 行目标数据已自动生成！",
  ],
  [
    /⚠️ 🦆 Самопроверка в DuckDB: автоматически совпало (\d+) из (\d+) строк\./g,
    "⚠️ 🦆 DuckDB Self-Check: $1 of $2 target rows matched automatically.",
    "⚠️ 🦆 DuckDB 自检：自动匹配了 $1 / $2 行目标数据。",
  ],
  [
    /Было строк: (\d+) • Будет добавлено: \+(\d+) \(итого: (\d+)\)/g,
    "Existing rows: $1 • To add: +$2 (total: $3)",
    "原有行数：$1 • 新增：+$2（合计：$3）",
  ],
  [
    /Новых целевых строк: (\d+) • Отметьте галочками таблицы, в которые нужно добавить сгенерированные строки:/g,
    "New target rows: $1 • Select the source tables to populate with synthesized rows:",
    "新增目标行：$1 • 请勾选需要写入合成数据的源表：",
  ],
  [
    /Предложенные таблицы \((\d+)\)/g,
    "Proposed Tables ($1)",
    "推荐源表 ($1)",
  ],
  [
    /Раздумья синтезатора \((\d+) шаг\.\)/g,
    "Synthesizer Reasoning ($1 steps)",
    "数据合成推理过程（共 $1 步）",
  ],
  [
    /Шаг #(\d+)/g,
    "Step #$1",
    "步骤 #$1",
  ],
  [
    /Входных целевых строк: (\d+) ➔ Передано вниз: (.*)/g,
    "Target input rows: $1 ➔ Pushed down: $2",
    "输入目标行：$1 ➔ 向下传递：$2",
  ],
  [
    /⚠️ Проекция колонки «([^»]+)»: обнаружена (.*) — математически обратить операцию для точного вычисления поля (.*) невозможно \(в источник подставлено базовое значение по типу колонки\)\./g,
    "⚠️ Projection of column '$1': detected $2 — cannot mathematically invert this operation to compute $3 (a default typed value was placed in the source).",
    "⚠️ 列 '$1' 的投影：检测到 $2 — 无法从数学上逆向推算字段 $3（已在源表中填入该类型的默认值）。",
  ],
  [
    /⚠️ Условие фильтрации \((.*)\): обнаружена (.*) — подобрать проходящее значение аналитически невозможно, проверьте колонку источника вручную\./g,
    "⚠️ Filter condition ($1): detected $2 — cannot solve analytically, please check the source column manually.",
    "⚠️ 过滤条件 ($1)：检测到 $2 — 无法解析求解，请手动检查源表列值。",
  ],
  [
    /Обнаружен паттерн Anti-Join \(LEFT JOIN «([^»]+)» \+ WHERE (.*) IS NULL\): пропускаем генерацию строк в «([^»]+)», чтобы не заблокировать выборку\./g,
    "Detected Anti-Join pattern (LEFT JOIN '$1' + WHERE $2 IS NULL): skipping row generation in '$3' to avoid blocking the result.",
    "检测到反连接模式 (LEFT JOIN '$1' + WHERE $2 IS NULL)：跳过在 '$3' 中生成行，以免阻塞查询结果。",
  ],
  [
    /Агрегат COUNT \((.*) = (\d+)\): размножаем группу на (\d+) стр\. детализации\./g,
    "COUNT aggregate ($1 = $2): multiplying group into $3 detail rows.",
    "COUNT 聚合 ($1 = $2)：将分组展开为 $3 行明细数据。",
  ],
  [
    /Обращение формулы SELECT \((.*) = '(.*)'\): подобраны значения базовых колонок\./g,
    "Inverted SELECT expression ($1 = '$2'): solved underlying source column values.",
    "逆向求解 SELECT 表达式 ($1 = '$2')：已推算出底层源列的值。",
  ],
  [
    /В COALESCE выбран дефолтный литерал на LEFT JOIN «([^»]+)»: пропускаем генерацию записи в правой таблице\./g,
    "COALESCE matched fallback literal on LEFT JOIN '$1': skipping row generation in the right table.",
    "COALESCE 在 LEFT JOIN '$1' 上命中默认字面量：跳过在右表中生成记录。",
  ],
  [
    /Общий справочник «([^»]+)»: найден существующий ключ (.*) = (.*)\./g,
    "Shared lookup table '$1': matched existing key $2 = $3.",
    "共享维表 '$1'：匹配到现有键值 $2 = $3。",
  ],
  [
    /Синхронизация ключа JOIN: (.*)\./g,
    "JOIN key synchronization: $1.",
    "JOIN 关联键同步：$1。",
  ],
  [
    /Применены ограничения фильтрации WHERE \/ JOIN ON \((\d+) усл\.\)\./g,
    "Applied WHERE / JOIN ON filter constraints ($1 cond.).",
    "已应用 WHERE / JOIN ON 过滤约束（$1 个条件）。",
  ],
  [
    /Анти-ограничение NOT EXISTS для «([^»]+)»: условие \((.*)\) обращено в FALSE\./g,
    "NOT EXISTS anti-constraint for '$1': condition ($2) inverted to FALSE.",
    "针对 '$1' 的 NOT EXISTS 反约束：已将条件 ($2) 取反为 FALSE。",
  ],
  [
    /Подзапрос фильтрации WHERE (.*) IN \(SELECT (.*) \.\.\.\): передаём ключ (.*) = '(.*)' во внутреннюю таблицу\./g,
    "WHERE filter subquery ($1 IN SELECT $2 ...): passing key $3 = '$4' into the inner table.",
    "WHERE 过滤子查询 ($1 IN SELECT $2 ...)：将键值 $3 = '$4' 传递至内部表。",
  ],
  [
    /Пивот-агрегация SUM\/COUNT\(CASE WHEN \.\.\.\): разделяем строку группы на (\d+) независимых стр\. детализации\./g,
    "Pivot aggregation SUM/COUNT(CASE WHEN ...): splitting group row into $1 independent detail rows.",
    "透视聚合 SUM/COUNT(CASE WHEN ...)：将分组行拆分为 $1 行独立明细。",
  ],
  [
    /Оконная функция ROW_NUMBER\/RANK \(требуется ранг rn = (\d+)\): создаём (\d+) стр\.-конкурентов в той же секции PARTITION BY с опережающей сортировкой ORDER BY\./g,
    "Window function ROW_NUMBER/RANK (target rank rn = $1): generating $2 rival rows in the same PARTITION BY group with preceding ORDER BY values.",
    "窗口函数 ROW_NUMBER/RANK（目标排名 rn = $1）：在同一 PARTITION BY 分区中生成 $2 行排序靠前的竞争行。",
  ],
  [
    /Дедупликация справочника «([^»]+)» по ключу JOIN \(защита от декартова умножения строк\)\./g,
    "Deduplicated lookup table '$1' by JOIN key (preventing Cartesian fan-out).",
    "按 JOIN 键对维表 '$1' 去重（防止笛卡尔积行膨胀）。",
  ],
  [
    /Маршрутизация UNION \((\d+) ветки\) по константам и фильтрам: (.*)\./g,
    "UNION routing ($1 branches) by constants and filters: $2.",
    "按常量与过滤条件路由 UNION（共 $1 个分支）：$2。",
  ],
  [
    /необратимая функция ([A-Z0-9_]+) \((.*?)\)/g,
    "non-reversible function $1 ($2)",
    "不可逆函数 $1 ($2)",
  ],
  [
    /динамическое извлечение из JSON \((.*?)\)/g,
    "dynamic JSON extraction ($1)",
    "动态 JSON 提取 ($1)",
  ],
  [
    /извлечение из JSON \((.*?)\)/g,
    "JSON extraction ($1)",
    "JSON 字段提取 ($1)",
  ],
  [
    /разворот массива UNNEST \((.*?)\)/g,
    "array UNNEST ($1)",
    "UNNEST 数组展开 ($1)",
  ],
  [
    /конструкция массива \((.*?)\)/g,
    "array constructor ($1)",
    "数组构造器 ($1)",
  ],
  [
    /Показать сгенерированные данные этого шага \((.*)\)/g,
    "Show synthesized data for this step ($1)",
    "查看该步骤生成的合成数据 ($1)",
  ],
  [
    /\(поля с необратимыми функциями \[([^\]]+)\] вычислены автоматически песочницей DuckDB\)/g,
    "(columns with non-reversible functions [$1] were computed automatically by the DuckDB sandbox)",
    "（含不可逆函数的列 [$1] 已由 DuckDB 沙箱自动计算）",
  ],
  [
    /Реестр необратимых функций ➔ (.*)/g,
    "Non-Reversible Functions Registry ➔ $1",
    "不可逆函数注册表 ➔ $1",
  ],
  [
    /пропущено при сверке колонок: (\d+)/g,
    "columns skipped in strict check: $1",
    "严格比对中跳过的列数：$1",
  ],
  [
    /Поля с необратимыми функциями (.*) исключены из строгой построчной сверки \(точные значения вычисляются самой песочницей DuckDB\)\./g,
    "Columns with non-reversible functions $1 are excluded from strict row-by-row matching (exact values are computed directly by the DuckDB sandbox).",
    "包含不可逆函数的列 $1 已从严格逐行比对中豁免（准确值由 DuckDB 沙箱直接计算）。",
  ],
  [
    /🕵️ Самопроверка и Сыщик \(Цикл #(\d+)\)/g,
    "🕵️ Self-Check & Detective (Cycle #$1)",
    "🕵️ 自检与侦探诊断（第 #$1 轮）",
  ],
  [
    /сошлось (\d+) из (\d+) стр\. \(досрочный выход\)/g,
    "matched $1 of $2 rows (early exit)",
    "已匹配 $1 / $2 行（提前退出）",
  ],
  [
    /сохранено (\d+) из (\d+) стр\./g,
    "preserved $1 of $2 rows",
    "已保留 $1 / $2 行",
  ],
  [
    /сошлось (\d+) из (\d+) стр\./g,
    "matched $1 of $2 rows",
    "已匹配 $1 / $2 行",
  ],
  [
    /Итерация #(\d+): (?:до коррекции )?сошлось (\d+) из (\d+) целевых строк/g,
    "Iteration #$1: matched $2 of $3 target rows",
    "迭代 #$1：已匹配 $2 / $3 行目标数据",
  ],
  [
    /\(обнаружено лишних дублей Fan-out: \+(\d+)\)/g,
    "(extra Fan-out duplicates detected: +$1)",
    "（检测到 Fan-out 额外重复行：+$1）",
  ],
  [
    /⏹️ Досрочный выход \(Zero-Delta\): В узле «([^»]+)» Сыщик обнаружил (.*) — ни одна входная строка математически не может пройти этот фильтр\./g,
    "⏹️ Early Exit (Zero-Delta): In node '$1', Detective found $2 — no input row can mathematically pass this filter.",
    "⏹️ 提前退出 (Zero-Delta)：在节点 '$1' 中侦探发现 $2 — 没有任何输入行能在数学上通过该过滤条件。",
  ],
  [
    /противоречивые условия равенства по полю «([^»]+)» \((.*) vs (.*)\)/g,
    "contradictory equality conditions on column '$1' ($2 vs $3)",
    "字段 '$1' 存在矛盾的等值条件 ($2 vs $3)",
  ],
  [
    /несовместимый диапазон по полю «([^»]+)»: \[(.*)\] И \[(.*)\]/g,
    "incompatible range on column '$1': [$2] AND [$3]",
    "字段 '$1' 存在互斥区间：[$2] 与 [$3]",
  ],
  [
    /⏹️ Досрочный выход \(Zero-Delta\): В узле «([^»]+)» условие фильтрации WHERE \[(.*)\] содержит (.*) — аналитический подбор значения невозможен\./g,
    "⏹️ Early Exit (Zero-Delta): In node '$1', filter WHERE [$2] contains $3 — analytical value solving is impossible.",
    "⏹️ 提前退出 (Zero-Delta)：节点 '$1' 的过滤条件 WHERE [$2] 含有 $3 — 无法解析反推输入值。",
  ],
  [
    /⏹️ Досрочный выход на итерации #(\d+) \(Zero-Delta\): набор входных строк достиг неподвижной точки\./g,
    "⏹️ Early Exit at iteration #$1 (Zero-Delta): input row set reached a fixed point.",
    "⏹️ 在第 #$1 轮迭代提前退出 (Zero-Delta)：输入行集合已达到不动点。",
  ],
  [
    /(?:🪟|📐) Коррекция ранга окна \(([^:]+): было (\d+) ➔ нужно (\d+)\): удалена лишняя строка-конкурент в «([^»]+)»\./g,
    "📐 Window rank correction ($1: was $2 ➔ target $3): removed redundant rival row in '$4'.",
    "📐 窗口排名修正（$1：原为 $2 ➔ 目标 $3）：已在 '$4' 中移除多余的竞争行。",
  ],
  [
    /🎯 Коррекция дрейфа значения по ключу \(([^)]+)\) \(в DuckDB было ([^=]+)=([^\s]+) вместо ([^)]+)\): поле «([^»]+)» масштабировано\./g,
    "🎯 Value-drift scaling for key ($1) (DuckDB produced $2=$3 instead of $4): scaled column '$5'.",
    "🎯 键值 ($1) 的数值漂移缩放（DuckDB 计算出 $2=$3，目标为 $4）：已按比例调整列 '$5'。",
  ],
  [
    /🎯 Коррекция дрейфа значения по ключу (\([^)]+\)|[^\s]+) \(в DuckDB было ([^=]+)=([^\s]+) вместо ([^)]+)\): поле «([^»]+)» (?:масштабировано|исправлено) \((.*) ➔ (.*)\)\./g,
    "🎯 Value-drift correction for key $1 (DuckDB produced $2=$3 instead of $4): adjusted '$5' ($6 ➔ $7).",
    "🎯 键值 $1 的数值漂移修正（DuckDB 计算出 $2=$3，目标为 $4）：已调整列 '$5' ($6 ➔ $7)。",
  ],
  [
    /🎯 Аддитивная коррекция по ключу \(([^)]+)\) \(в DuckDB было ([^=]+)=([^\s]+) вместо ([^)]+)\): поле «([^»]+)» скорректировано с учётом размера группы \((\d+) стр\.\)\./g,
    "🎯 Additive group correction for key ($1) (DuckDB produced $2=$3 instead of $4): adjusted '$5' across group size ($6 rows).",
    "🎯 键值 ($1) 的分组加性修正（DuckDB 计算出 $2=$3，目标为 $4）：已按分组大小（$6 行）修正列 '$5'。",
  ],
  [
    /🎯 Коррекция значения по ключу \(([^)]+)\): поле «([^»]+)» установлено в '(.*)'\./g,
    "🎯 Value correction for key ($1): set column '$2' to '$3'.",
    "🎯 键值 ($1) 的字段修正：已将列 '$2' 设为 '$3'。",
  ],
  [
    /🎯 Коррекция значения по ключу ([^:]+): поле «([^»]+)» установлено в '(.*)'\./g,
    "🎯 Value correction for key $1: set column '$2' to '$3'.",
    "🎯 键值 $1 的字段修正：已将列 '$2' 设为 '$3'。",
  ],
  [
    /🕵️ Диагноз Сыщика для целевой строки #(\d+) \(([^)]+)\): (.*)/g,
    "🕵️ Detective diagnosis for target row #$1 ($2): $3",
    "🕵️ 侦探对目标行 #$1 ($2) 的诊断：$3",
  ],
  [
    /🕵️ Патч по наводке Сыщика \((.*) ➔ (WHERE|HAVING) \[(.*)\]\): исправлена строка в «([^»]+)»\./g,
    "🕵️ Detective culprit patch ($1 ➔ $2 [$3]): updated row in '$4'.",
    "🕵️ 按侦探线索修补 ($1 ➔ $2 [$3])：已更新表 '$4' 中的行。",
  ],
  [
    /🔗 Синхронизация JOIN по наводке Сыщика \((.*)\): прописан ключ (.*) = (.*) в «([^»]+)»\./g,
    "🔗 Detective JOIN sync ($1): set key $2 = $3 in '$4'.",
    "🔗 按侦探线索同步 JOIN ($1)：已在 '$4' 中设置键值 $2 = $3。",
  ],
  [
    /Устранение Fan-out дублей \(Режим №2 Сыщика\): в таблице «([^»]+)» удалено (\d+) дублирующих строк справочника\./g,
    "Fan-out duplicate removal (Detective Mode #2): removed $2 duplicate lookup rows in '$1'.",
    "消除 Fan-out 重复（侦探模式 #2）：已从表 '$1' 中移除 $2 行重复维表记录。",
  ],
  [
    /Устранение Fan-out размножения на JOIN \((.*)\): разведены слипшиеся ключи связки \(назначен ключ (.*)\)\./g,
    "JOIN Fan-out resolution ($1): separated collided join keys (assigned key $2).",
    "消除 JOIN 行膨胀 ($1)：已分离冲突的关联键（分配新键 $2）。",
  ],
  [
    /✅ Итог после дообогащения \(Цикл #(\d+)\): сошлось (\d+) из (\d+) строк \(100% совпадение без дублей!\)/g,
    "✅ Enrichment result (Cycle #$1): matched $2 of $3 rows (100% match, zero duplicates!)",
    "✅ 第 #$1 轮补全结果：匹配 $2 / $3 行（100% 完美匹配，零重复！）",
  ],
  [
    /⚠️ Итог после дообогащения \(Цикл #(\d+)\): сошлось (\d+) из (\d+) строк \(лишних дублей: (\d+)\)/g,
    "⚠️ Enrichment result (Cycle #$1): matched $2 of $3 rows (extra duplicates: $4)",
    "⚠️ 第 #$1 轮补全结果：匹配 $2 / $3 行（多余重复行：$4）",
  ],
  [
    /🔄 Итог после дообогащения \(Цикл #(\d+)\): сошлось (\d+) из (\d+) строк \(продолжаем подбор для (\d+) стр\.\)/g,
    "🔄 Enrichment result (Cycle #$1): matched $2 of $3 rows (continuing for $4 remaining rows)",
    "🔄 第 #$1 轮补全结果：匹配 $2 / $3 行（继续求解剩余 $4 行）",
  ],
  [
    /⚠️ Проекция колонки «([^»]+)»: обнаружена (.*) — математически обратить операцию для точного вычисления поля (.*) невозможно \(в источник подставлено базовое значение, а при построчной сверке колонка «([^»]+)» помечена как необратимая\)\./g,
    "⚠️ Projection of column '$1': detected $2 — cannot mathematically invert this operation to compute $3 (a default value was placed in the source, and column '$4' is marked as non-reversible during row-by-row verification).",
    "⚠️ 列 '$1' 的投影：检测到 $2 — 无法从数学上逆向推算字段 $3（源表已填入默认值，逐行校验时已将列 '$4' 标记为不可逆）。",
  ],
  [
    /Одновременные MIN и MAX по колонке «([^»]+)» \((.*) \.\. (.*)\): распределяем границы по разным строкам группы\./g,
    "Simultaneous MIN and MAX on column '$1' ($2 .. $3): distributing bounds across group rows.",
    "列 '$1' 同时存在 MIN 和 MAX ($2 .. $3)：将上下界分配至同组的不同行。",
  ],
  [
    /Агрегат COUNT\(DISTINCT ([^)]+)\) = (\d+): генерируем (\d+) уникальных значений в группе\./g,
    "COUNT(DISTINCT $1) = $2 aggregate: generating $3 distinct values in the group.",
    "COUNT(DISTINCT $1) = $2 聚合：在分组内生成 $3 个不同值。",
  ],
  [
    /Оконная функция ROW_NUMBER\/RANK \(rn = (\d+)\): предшествующие строки более высокого ранга уже присутствуют в целевом наборе \(дополнительные строки-конкуренты не требуются\)\./g,
    "Window function ROW_NUMBER/RANK (rn = $1): higher-ranked rows are already present in the target set (no extra rival rows needed).",
    "窗口函数 ROW_NUMBER/RANK (rn = $1)：更高排名的前置行已存在于目标集中（无需额外生成竞争行）。",
  ],
  [
    /Оконная функция ROW_NUMBER\/RANK \(требуется ранг rn = (\d+)\): создаём (\d+) недостающих стр\.-конкурентов в той же секции PARTITION BY с опережающей сортировкой ORDER BY\./g,
    "Window function ROW_NUMBER/RANK (target rank rn = $1): generating $2 missing rival rows in the same PARTITION BY partition with preceding ORDER BY values.",
    "窗口函数 ROW_NUMBER/RANK（目标排名 rn = $1）：在同一 PARTITION BY 分区中补齐 $2 行排序靠前的竞争行。",
  ],
  [
    /Слияние веток ➔ (.*)/g,
    "Branch Merge ➔ $1",
    "分支合并 ➔ $1",
  ],
  [
    /\(склеено по ключу: (\d+)\)/g,
    "(merged by key: $1)",
    "（按主键合并：$1）",
  ],
  [
    /Алмазное слияние \(Diamond Merge\) для «([^»]+)»: объедин[еe]но (\d+) пар строк с общим ID и неконфликтующими полями \(включая ключи JSON\) из разных веток графа\./g,
    "Diamond Merge for '$1': merged $2 row pairs sharing the same ID and compatible columns (including JSON keys) across graph branches.",
    "针对 '$1' 的菱形合并 (Diamond Merge)：已合并来自不同图分支、具有相同 ID 且字段兼容（含 JSON 键）的 $2 对数据行。",
  ],
  [
    /Показаны (\d+) из (\d+)/g,
    "Showing $1 of $2",
    "显示 $1 / 共 $2",
  ],
  [
    /Отменить: (.*) \(Ctrl\+Z, в стеке: (\d+)\)/g,
    "Undo: $1 (Ctrl+Z, in stack: $2)",
    "撤销：$1（Ctrl+Z，栈中剩余：$2）",
  ],
  [
    /Повторить: (.*) \(Ctrl\+Y \/ Ctrl\+Shift\+Z, в стеке: (\d+)\)/g,
    "Redo: $1 (Ctrl+Y / Ctrl+Shift+Z, in stack: $2)",
    "重做：$1（Ctrl+Y / Ctrl+Shift+Z，栈中剩余：$2）",
  ],
  [
    /↩️ Отменено: (.*)/g,
    "↩️ Undone: $1",
    "↩️ 已撤销：$1",
  ],
  [
    /↪️ Возвращено: (.*)/g,
    "↪️ Redone: $1",
    "↪️ 已重做：$1",
  ],
  [
    /Выбрано: (\d+)/g,
    "Selected: $1",
    "已选：$1",
  ],
  [
    /📋 Копировать \((\d+)\)/g,
    "📋 Copy ($1)",
    "📋 复制 ($1)",
  ],
  [
    /🟩 DDL \((\d+)\)/g,
    "🟩 DDL ($1)",
    "🟩 建表 DDL ($1)",
  ],
  [
    /🟨 INSERT \((\d+)\)/g,
    "🟨 INSERT ($1)",
    "🟨 插入 INSERT ($1)",
  ],
  [
    /🟦 Запросы \((\d+)\)/g,
    "🟦 Queries ($1)",
    "🟦 查询 ($1)",
  ],
  [
    /📋 Скопировано блоков в буфер обмена: (\d+) шт\.!/g,
    "📋 Copied $1 block(s) to clipboard!",
    "📋 已复制 $1 个代码块到剪贴板！",
  ],
  [
    /🗑️ Удалено выбранных блоков: (\d+) шт\. \(Ctrl\+Z для отката\)/g,
    "🗑️ Deleted $1 selected block(s) (press Ctrl+Z to undo)",
    "🗑️ 已删除 $1 个选中的代码块（按 Ctrl+Z 可撤销）",
  ],
  [
    /⬆️ Перенос блоков в начало \((\d+) шт\.\) выполнен!/g,
    "⬆️ Moved $1 block(s) to the top of the script!",
    "⬆️ 已将 $1 个代码块移至脚本顶部！",
  ],
  [
    /⬇️ Перенос блоков в конец \((\d+) шт\.\) выполнен!/g,
    "⬇️ Moved $1 block(s) to the bottom of the script!",
    "⬇️ 已将 $1 个代码块移至脚本底部！",
  ],
  [
    /📋 Добавлено новых строк из буфера: (\d+) \(шапка распознана автоматически\)!/g,
    "📋 Added $1 new row(s) from clipboard (header row auto-detected)!",
    "📋 已从剪贴板添加 $1 行新数据（已自动识别表头）！",
  ],
  [
    /Целевые строки пользователя для витрины «([^»]+)» \((\d+) стр\.\)/g,
    "User-Requested Target Rows for Mart '$1' ($2 rows)",
    "用户请求的目标集市 '$1' 数据行（共 $2 行）",
  ],
]);