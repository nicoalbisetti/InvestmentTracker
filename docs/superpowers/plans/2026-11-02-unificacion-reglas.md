# Unificación de reglas Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Evitar y limpiar reglas de clasificación redundantes: sugerir ampliar una regla existente al clasificar en Revisar, y proponer unificar grupos de reglas similares en Configuración → Reglas, advirtiendo conflictos antes de crear o borrar.

**Architecture:** Un servicio nuevo `rule_suggest.py` concentra la lógica (similitud, patrón ampliado/unificado, chequeo de conflictos) sin tocar el motor de matching. `routers/rules.py` y `routers/transactions.py` exponen endpoints finos sobre él. El frontend usa `confirm()` en `MovementsTab` (mismo idioma que hoy) y un modal nuevo en `RulesTab`.

**Tech Stack:** FastAPI + SQLAlchemy (SQLite, `backend/expenses.db`), pytest; React/TS con axios (`frontend/src/api/expenses.ts`). Usar `bun`, no `npm`.

**Spec:** `docs/superpowers/specs/2026-11-02-unificacion-reglas-design.md`

## Global Constraints

- Patrones = regex case-insensitive sobre `field`; las claves de `merchant_normalized` salen de `match_key` (`services/normalize.py`): mayúsculas, sin acentos ni símbolos.
- Reglas seed (`origin == "seed"`) nunca se unifican, borran ni se incluyen en grupos.
- Conflictos = **advertencia, no bloqueo**; nada se borra antes de confirmar.
- Borrado de reglas viejas + creación de la unificada en **una sola transacción**; los movimientos con `rule_id` de una regla borrada se reasignan a la unificada si el nuevo patrón los matchea (si no, `rule_id = NULL`).
- Prioridad de la regla unificada = la **mínima** del grupo.
- Cuando no hay fragmento común claro, el patrón unificado son **alternativas** (`A|B|C`) y debe matchear todo lo que matcheaba cada original.
- En Revisar solo se sugieren candidatas con el **mismo `field`**; al ampliar se conservan los `set_*` de la regla existente.
- No cambiar `services/classifier.py` ni el modelo `ExpRule`.
- Al terminar: actualizar `CONTEXT.md` (páginas, endpoints, features, fecha) y notificar por Slack DM a `U0AMM6VFQ7L`.

## Review Focus

- Regla con regex no literal (`.*`, `\d`, grupos): se trata como opaca; no entra en similitud ni grupos, y nunca rompe la sugerencia.
- Patrón existente ya con alternativas y anclas (`^A$|^B$`): ampliar agrega una rama, no duplica si ya matchea la clave.
- Reglas con distinto `account_id`, inactivas o con distinto `set_*`: nunca se agrupan.
- Fragmentos cortos (`GAS` vs `GASTRONOMIA`): no generan candidatas ni grupos (mínimo `MIN_FRAGMENT = 8`).
- `rule_ids` obsoletos o seed en `unify`: error sin cambios parciales; sin reglas o clave vacía: respuesta vacía / 422, no excepción.

---

## File Structure

- Create `backend/app/expenses/services/rule_suggest.py`: lógica pura + chequeo de conflictos.
- Modify `backend/app/expenses/routers/rules.py`: `preview` con conflictos, `POST /suggest`, `GET /similar-groups`, `POST /unify`.
- Modify `backend/app/expenses/routers/transactions.py`: `TxPatch.extend_rule_id`.
- Create `backend/tests/expenses/test_rule_unification.py`.
- Modify `frontend/src/api/expenses.ts`, `components/expenses/MovementsTab.tsx`, `components/expenses/RulesTab.tsx`; create `components/expenses/RuleCleanupModal.tsx`.
- Modify `CONTEXT.md`.

---

### Task 1: Lógica pura de similitud y patrones

**Files:**
- Create: `backend/app/expenses/services/rule_suggest.py`
- Test: `backend/tests/expenses/test_rule_unification.py` (helpers `acct`, `pending`, `cat` copiados de `test_review_tools.py:12-35`)

**Interfaces:**
- Produces (todo en `rule_suggest.py`):
  - `MIN_FRAGMENT = 8`, `MIN_COMMON = 12`
  - `literal_core(pattern: str) -> Optional[str]`: quita `^`/`$` externos y `re.escape`; devuelve el texto literal en mayúsculas, o `None` si el patrón no es literal ni alternativa de literales.
  - `longest_common_substring(a: str, b: str) -> str`
  - `signature(rule: ExpRule) -> tuple`: `(account_id, field, amount_sign, set_kind, set_category_id, set_entity_id, set_merchant, set_needs_review, set_counterparty_account_id, set_exclude_from_audit)`
  - `extend_pattern(pattern: str, key: str) -> str`: devuelve `pattern` si ya matchea `key` (con `re.search`, I), si no `f"{pattern}|^{re.escape(key)}$"`.
  - `unified_pattern(rules: list[ExpRule]) -> str`: si el LCS de todos los `literal_core` mide ≥ `MIN_COMMON`, `re.escape(lcs)`; si no, alternativas con los patrones originales unidos por `|` (deduplicados, orden por id).
  - `find_candidates(rules: list[ExpRule], *, key: str, field: str, amount_sign: str, kind: str, category_id: Optional[int]) -> list[ExpRule]`: activas, no seed, mismo field/sign/kind/category, `literal_core` no `None` y `longest_common_substring(core, key)` de largo ≥ `MIN_FRAGMENT`; ordenadas por largo del fragmento descendente.
  - `group_rules(rules: list[ExpRule]) -> list[list[ExpRule]]`: activas no seed con `literal_core`, agrupadas por `signature`, y dentro de cada firma en componentes conexos donde dos reglas se conectan si su LCS ≥ `MIN_FRAGMENT`; solo grupos de ≥ 2.

- [ ] **Step 1: Tests** (en `test_rule_unification.py`, usando objetos `ExpRule` sin persistir)
  - `test_literal_core_strips_anchors_and_rejects_regex`: `literal_core("^WWWCAMUZZIGASPAMPEANA$") == "WWWCAMUZZIGASPAMPEANA"`, `literal_core(r"^FOO.*BAR$") is None`.
  - `test_unified_pattern_camuzzi_uses_alternation`: con las 5 reglas de Camuzzi (ids 338, 597, 522, 311, 591; LCS `GASPAMPEANA` mide 11 < 12) el resultado es alternativas y `re.search(unified, key, re.I)` es verdadero para las cinco claves.
  - `test_unified_pattern_uses_shared_fragment_when_long`: `^WWWCAMUZZIGASPAMPEANA$` + `^PAGODESERVICIOCAMUZZIGASPAMPEANA$` → `CAMUZZIGASPAMPEANA`.
  - `test_extend_pattern_adds_branch_once`: ampliar `^WWWCAMUZZI$` con `PAGOCAMUZZI` matchea ambas; llamar de nuevo devuelve el mismo string.
  - `test_find_candidates_ignores_short_fragments`: clave `GASTRONOMIAXYZ` no hace candidata a `^GAS$` ni a `^GASTON$`.
  - `test_group_rules_respects_signature`: dos reglas con mismo texto pero distinta categoría, o una inactiva, o seed, no forman grupo; las 5 de Camuzzi con misma firma forman 1 grupo.

- [ ] **Step 2:** Run `cd backend && bun run test -- -t "literal_core or unified_pattern or extend_pattern or find_candidates or group_rules"` (o `pytest backend/tests/expenses/test_rule_unification.py -v`). Expected: FAIL (módulo inexistente).

- [ ] **Step 3: Implement** las funciones de Interfaces en `rule_suggest.py`. `literal_core`: quitar un `^` inicial y un `$` final, aceptar `|` de ramas literales, rechazar si queda algún metacarácter regex sin escapar (`.*+?()[]{}\\`); `re.escape` produce solo alfanuméricos para claves de `match_key`, así que bastan alfanuméricos. LCS por programación dinámica (los strings son cortos).

- [ ] **Step 4:** Re-run los tests. Expected: PASS.

- [ ] **Step 5: Commit**
```bash
git add backend/app/expenses/services/rule_suggest.py backend/tests/expenses/test_rule_unification.py
git commit -m "feat(expenses): lógica de similitud y unificación de patrones de reglas"
```

---

### Task 2: Chequeo de conflictos y preview

**Files:**
- Modify: `backend/app/expenses/services/rule_suggest.py`, `backend/app/expenses/routers/rules.py:57-63`
- Test: `backend/tests/expenses/test_rule_unification.py`

**Interfaces:**
- Consumes: `rules_svc.matches_pending(rule, tx)` (`services/rules.py`), `ExpTransaction.classification_source/rule_id/kind/category_id`.
- Produces:
  - `check_conflicts(db: Session, probe: ExpRule, *, replaces: Sequence[int] = ()) -> dict` con claves: `manual: {count, sample}`, `other_rules: [{rule_id, count, sample}]`, `shadowed_by: [rule_id]`, `lost: {count, sample}`. `probe` es un `ExpRule` sin persistir con `priority`, `pattern`, `field`, `amount_sign`, `set_kind`, `set_category_id`. Escanea **todos** los movimientos que matchea `probe`: si `classification_source == "manual"` y `(kind, category_id)` difiere de `(probe.set_kind, probe.set_category_id)` → `manual`; si `classification_source == "rule"`, `rule_id not in replaces` y difiere → `other_rules` agrupado por `rule_id`; de esas reglas, las que tienen `(priority, id)` anterior al de `probe` van en `shadowed_by`. `lost`: movimientos con `rule_id in replaces` que `probe` ya no matchea.
  - `POST /api/expenses/rules/preview` acepta además `replaces: list[int] = []` y devuelve, sin cambiar `count`/`sample`, la clave nueva `conflicts` (resultado de `check_conflicts`).

- [ ] **Step 1: Tests**
  - `test_conflicts_flags_manual_and_other_rule`: un movimiento manual de categoría A, otro clasificado por regla R2 de categoría B, ambos matcheados por un probe de categoría C → `manual.count == 1`, `other_rules[0].rule_id == R2.id`.
  - `test_conflicts_ignore_replaced_rules_and_same_classification`: mismas reglas pasadas en `replaces` y movimientos con la misma categoría del probe no aparecen.
  - `test_conflicts_lost`: movimiento con `rule_id` de una regla en `replaces` que el probe no matchea → `lost.count == 1`.
  - `test_preview_endpoint_returns_conflicts` (con `client`): `POST /api/expenses/rules/preview` responde 200 con `conflicts` presente y `count` intacto.

- [ ] **Step 2:** Run los tests nuevos. Expected: FAIL.
- [ ] **Step 3: Implement** `check_conflicts` y extender `preview_rule` (modelo `PreviewIn(RuleIn)` con `replaces`).
- [ ] **Step 4:** Run `bun run test` sobre `test_rule_unification.py` y `test_review_tools.py`. Expected: PASS (preview existente sigue funcionando).
- [ ] **Step 5: Commit** `feat(expenses): chequeo de conflictos de reglas en preview`.

---

### Task 3: Sugerencia y ampliación al clasificar (Revisar)

**Files:**
- Modify: `backend/app/expenses/routers/rules.py`, `backend/app/expenses/routers/transactions.py:101-110,151-160`
- Test: `backend/tests/expenses/test_rule_unification.py`, mantener `test_linking_summary.py::test_patch_manual_create_rule_and_unlink` en verde.

**Interfaces:**
- Consumes: `find_candidates`, `extend_pattern`, `check_conflicts`.
- Produces:
  - `POST /api/expenses/rules/suggest`, body `{tx_id: int, kind: Optional[str], category_id: Optional[int], entity_id: Optional[int]}` → `{key, candidates: [{rule: <_out(rule)>, proposed_pattern, conflicts}], new_rule_conflicts}`. Usa `kind`/`category_id` del body o, si faltan, los del movimiento; `field = "merchant_normalized"`, `amount_sign` por signo del movimiento (igual que `patch_transaction`). 404 si no existe el movimiento; 422 si la clave está vacía.
  - `TxPatch.extend_rule_id: Optional[int] = None`. Si viene (y no `create_rule`), después de aplicar la clasificación manual: carga la regla (404 si no existe, 409 si es seed), `rule.pattern = extend_pattern(rule.pattern, key)`, `origin = "manual"`, `apply_rule_to_pending`, y devuelve `rule_applied_to` como hoy. Los `set_*` de la regla no se modifican.

- [ ] **Step 1: Tests**
  - `test_suggest_returns_existing_rule_candidate`: regla `^WWWCAMUZZIGASPAMPEANA$` (categoría X, negativa); movimiento pendiente "PAGO DE SERVICIO CAMUZZI GAS PAMPEANA" → `candidates[0].rule.id` es esa regla y `proposed_pattern` matchea ambas claves.
  - `test_suggest_no_candidate_for_different_category_or_field`: sin candidatas si la categoría elegida difiere o la regla es de `description_raw`.
  - `test_patch_extend_rule_id_extends_instead_of_creating`: tras `PATCH /transactions/{id}` con `extend_rule_id`, el conteo de reglas no cambia, el patrón de la regla ahora matchea el texto nuevo, los otros pendientes equivalentes quedan reclasificados y el movimiento queda `manual`.
  - `test_patch_extend_seed_rule_is_409`.

- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Implement** el endpoint y `extend_rule_id`; calcular la clave con `match_key(t.merchant_normalized or t.description_raw)` igual que el bloque `create_rule`.
- [ ] **Step 4:** Run los tests de Task 3 + `test_linking_summary.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(expenses): sugerir y ampliar regla existente al clasificar`.

---

### Task 4: Grupos similares y unificación (Configuración)

**Files:**
- Modify: `backend/app/expenses/routers/rules.py`
- Test: `backend/tests/expenses/test_rule_unification.py`

**Interfaces:**
- Consumes: `group_rules`, `unified_pattern`, `signature`, `check_conflicts`.
- Produces:
  - `GET /api/expenses/rules/similar-groups` → `[{rule_ids: [int], rules: [<_out>], proposed_pattern, priority, matched: {count, sample}, conflicts}]`. `priority` = mínima del grupo; `conflicts` calculado con `replaces = rule_ids`.
  - `POST /api/expenses/rules/unify`, body `{rule_ids: list[int], pattern: str}` → `{rule: <_out>, deleted: [int], repointed: int, applied: int}`. Valida (422 sin tocar nada): ≥ 2 ids, todos existen (404), ninguno seed (409), misma `signature` (422), `pattern` compila. En una transacción: crea la regla con la firma común, `priority = min`, `origin="manual"`; los movimientos con `rule_id` en las viejas pasan a la nueva si `matches_pending` es verdadero, si no `rule_id = NULL`; borra las viejas; `commit`. Luego `apply_rule_to_pending`. Ante cualquier excepción, `rollback` y error 500 sin cambios parciales.

- [ ] **Step 1: Tests**
  - `test_similar_groups_camuzzi`: 5 reglas Camuzzi + 1 de otra categoría + 1 seed + 1 inactiva → un solo grupo con las 5 ids, `priority` = mínimo, `proposed_pattern` matchea las 5 claves.
  - `test_unify_replaces_rules_and_repoints_transactions`: tras `POST /unify`, las 5 viejas ya no existen, existe 1 nueva con prioridad mínima, y los movimientos con `rule_id` viejo apuntan a la nueva; el total de reglas baja en 4.
  - `test_unify_rejects_seed_mixed_signature_and_stale_ids`: cada caso devuelve 409/422/404 y el conteo de reglas no cambia.
  - `test_unify_pattern_not_matching_original_sets_rule_id_null`: movimiento no matcheado por el patrón nuevo queda con `rule_id is None`.

- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3: Implement** ambos endpoints. Registrar `similar-groups` antes de `/{rule_id}` si hiciera falta para evitar choque de rutas.
- [ ] **Step 4:** Run `bun run test` completo de `backend/tests/expenses`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(expenses): detectar y unificar reglas similares`.

---

### Task 5: Frontend — flujo en Revisar

**Files:**
- Modify: `frontend/src/api/expenses.ts:56-57,136-146`, `frontend/src/components/expenses/MovementsTab.tsx:70-83`

**Interfaces:**
- Produces en `api/expenses.ts`:
  - `export interface RuleConflicts { manual: { count: number; sample: unknown[] }; other_rules: { rule_id: number; count: number }[]; shadowed_by: number[]; lost: { count: number } }`
  - `previewRule(d): Promise<{ count: number; conflicts: RuleConflicts }>` (ampliar el tipo existente)
  - `suggestRules(d: { tx_id: number; kind?: string; category_id?: number | null; entity_id?: number | null }): Promise<{ key: string; candidates: { rule: ExpRule; proposed_pattern: string; conflicts: RuleConflicts }[]; new_rule_conflicts: RuleConflicts }>`
  - `getSimilarGroups(): Promise<SimilarGroup[]>`, `unifyRules(d: { rule_ids: number[]; pattern: string }): Promise<{ rule: ExpRule; deleted: number[]; repointed: number; applied: number }>` (se usan en Task 6)
  - `conflictSummary(c: RuleConflicts): string` (texto en español, vacío si no hay conflictos).

- [ ] **Step 1:** Agregar tipos y funciones en `api/expenses.ts`.
- [ ] **Step 2:** En `MovementsTab.edit`, cuando `makeRule && t.merchant`: llamar `suggestRules`; si hay `candidates`, `confirm` mostrando el patrón de la regla existente, el patrón propuesto y `conflictSummary`; Aceptar → `body.extend_rule_id = candidate.rule.id`; Cancelar → seguir al flujo actual de "crear regla nueva", cuyo `confirm` ahora incluye `conflictSummary(probe.conflicts)`. Sin candidatas, comportamiento actual más la advertencia de conflictos.
- [ ] **Step 3:** Run `bun run typecheck` y `bun run lint:file -- "frontend/src/components/expenses/MovementsTab.tsx"`. Expected: sin errores.
- [ ] **Step 4:** Verificar en el navegador (skill `run`): clasificar un movimiento de Camuzzi en Revisar con "crear regla" muestra la sugerencia de ampliar la regla existente. Si no se puede correr la UI, decirlo explícitamente.
- [ ] **Step 5: Commit** `feat(expenses): sugerir reutilizar regla al clasificar en Revisar`.

---

### Task 6: Frontend — limpieza en Configuración → Reglas

**Files:**
- Create: `frontend/src/components/expenses/RuleCleanupModal.tsx`
- Modify: `frontend/src/components/expenses/RulesTab.tsx` (botón junto a los controles existentes; recargar reglas al cerrar)

**Interfaces:**
- Consumes: `getSimilarGroups`, `unifyRules`, `conflictSummary`, `Modal` (`components/ui/Modal`).
- Produces: `export default function RuleCleanupModal(props: { open: boolean; onClose: () => void; onDone: () => void })`.

- [ ] **Step 1:** Implementar el modal: al abrir llama `getSimilarGroups`; por grupo muestra las reglas (patrón), el patrón propuesto editable, cuántos movimientos matchea y `conflictSummary` en color de advertencia; botón "Unificar y borrar N reglas" con `confirm` que lista los patrones que se borrarán; tras `unifyRules` quita el grupo de la lista y llama `onDone`. Estado vacío: "No hay reglas similares". Errores con `apiErrorDetail`.
- [ ] **Step 2:** Agregar en `RulesTab` el botón "Limpiar reglas similares" que abre el modal; `onDone` recarga la lista.
- [ ] **Step 3:** Run `bun run typecheck` y `bun run lint:file -- "frontend/src/components/expenses/RuleCleanupModal.tsx" "frontend/src/components/expenses/RulesTab.tsx"`. Expected: sin errores.
- [ ] **Step 4:** Verificar en el navegador sobre una copia de la base (no sobre `expenses.db` real): el grupo de Camuzzi aparece, se unifica y la lista baja 4 reglas.
- [ ] **Step 5: Commit** `feat(expenses): modal de limpieza de reglas similares`.

---

### Task 7: Documentación y cierre

**Files:**
- Modify: `CONTEXT.md` (sección "Páginas del Frontend": Revisar y Configuración→Reglas; "Endpoints Implementados": `/rules/suggest`, `/rules/similar-groups`, `/rules/unify`, `preview.conflicts`, `TxPatch.extend_rule_id`; "Features Implementados": unificación de reglas; fecha del documento)

- [ ] **Step 1:** Actualizar `CONTEXT.md` como indica `.claude/CLAUDE.md`.
- [ ] **Step 2:** Run `bun run lint:claude && bun run test`. Expected: PASS.
- [ ] **Step 3: Commit** `docs: unificación de reglas en CONTEXT.md`.
- [ ] **Step 4:** Enviar DM de Slack a `U0AMM6VFQ7L` avisando que el feature terminó.
