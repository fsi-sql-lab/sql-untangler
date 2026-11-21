# 📐 Математическая и алгоритмическая спецификация SQLUntangler

В этом разделе собрано формальное описание алгоритмов и структур данных, лежащих в основе **SQLUntangler**:

1. [**01. Графовая модель и топология (`AST ⇄ DAG`)**](01_graph_and_topology.md)
   * Прямое расплетение (`Unroll`) и топологическая скрутка Канна (`Weave`), инвариант обратимости и 3 алгоритма пространственной укладки графа (`Boxes`, `Swimlanes`, `Sugiyama` с эвристикой `Sink-Pull`).
2. [**02. Алгебра переноса предикатов (`Predicate Pushdown / Pullup`)**](02_predicate_algebra.md)
   * Тождества реляционной алгебры, асимметрия `LEFT JOIN`, матрица классификации `🟢 SAFE / 🟡 WARNING / 🔴 FORBIDDEN`, символьное переписывание выражений, автопроброс транзитных колонок и двухконтурный контроль в `DuckDB`.
3. [**03. Поколоночный и построчный линедж (`CLL + RLL`) и алгоритмы Сыщика**](03_lineage_and_detective.md)
   * Сквозной `CLL` сквозь `SELECT *` и `Self-Join`, принцип локализации данных (`ε − δ`), двусторонний прыжок по ключам связки (`Bidirectional Join Key Pivot`) и 4 режима Детерминированного Сыщика.
4. [**04. Обратный синтез данных (`∫ f(x) dx = F(x) + C`) и замкнутый цикл с Сыщиком**](04_reverse_data_synthesis.md)
   * Четырёхфазный решатель `_solve_single_select`, матрица обратимых и необратимых функций, формулы расщепления групп `COUNT(DISTINCT)` / `MIN+MAX` / `SUM` со скидкой и итеративный цикл самолечения данных с монотонным предохранителем.
5. [**05. Архитектура форматера, `Lossless AST Guard` и 9 диалектов**](05_lossless_ast_formatter.md)
   * Каноническая верификация эквивалентности дерева разбора и сохранения комментариев, 4 пресета + 11 осей настройки стиля и двухтрактовая транспиляция между 9 СУБД.

---

## 📚 Теоретический фундамент и классические работы

Алгоритмы, реализованные в **SQLUntangler**, опираются на следующие фундаментальные работы по теории баз данных и визуализации графов:

1. **E. F. Codd (1970)** — *A Relational Model of Data for Large Shared Data Banks* (Communications of the ACM, 13(6), 377–387) — реляционная алгебра (σ, π, ⋈) и тождества переноса предикатов.
2. **A. B. Kahn (1962)** — *Topological Sorting of Large Networks* (Communications of the ACM, 5(11), 558–562) — алгоритм топологической сортировки DAG при обратной скрутке `CTE` в секцию `WITH`.
3. **K. Sugiyama, S. Tagawa, M. Toda (1981)** — *Methods for Visual Understanding of Hierarchical System Structures* (IEEE Transactions on Systems, Man, and Cybernetics, 11(2), 109–125) — иерархическая укладка графов, фиктивные узлы и барицентрическая минимизация пересечений рёбер.
4. **J. Cheney, L. Chiticariu, W.-C. Tan (2009)** — *Provenance in Databases: Why, How, and Where* (Foundations and Trends in Databases, 1(4), 379–474) и **A. Chapman, H. V. Jagadish (2009)** — *Why Not?* (SIGMOD '09, 523–534) — теоретический базис диагностики *Why / Why-Not Provenance*.