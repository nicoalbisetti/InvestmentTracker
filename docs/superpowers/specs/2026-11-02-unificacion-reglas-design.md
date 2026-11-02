# Unificación de reglas de clasificación (módulo expenses)

## Intención y por qué

Hoy hay 603 reglas en `exp_rules` (63 seed, 540 manuales). Al clasificar un movimiento con `create_rule=true` (`routers/transactions.py`, `PATCH /transactions/{id}`), el patrón es la clave completa normalizada del texto (`re.escape(match_key(merchant_normalized or description_raw))`, ver `services/normalize.py`) y se compara contra el texto entero. Cada variante que escribe el banco necesita su propia regla. Ejemplo real, todas con la misma categoría (7), kind `expense`, signo negativo, campo `merchant_normalized`, prioridad 50:

- `^WWWCAMUZZIGASPAMPEANA$` (id 338)
- `^PAGODESERVICIOCAMUZZIGASPAMPEANA$` (id 597)
- `^COMPRACONTARJETADEDEBITOWWWCAMUZZIGASPAMPEANATARJNRO$` (id 522)
- `^PAGODESERVICIOSGASPAMPEANA2965$` (id 311)
- `^GASPAMPEANA$` (id 591)

Todas podrían ser una sola. El usuario quiere dejar de acumular reglas redundantes y limpiar las existentes.

## Alcance: dos funciones independientes

### A. Sugerir reutilizar una regla al clasificar en Revisar

Cuando el usuario clasifica un movimiento en Revisar y pide crear regla:

1. Se buscan reglas existentes "parecidas": misma categoría/kind/signo elegidos para el movimiento y un fragmento de texto en común con el movimiento (criterio exacto de similitud: lo define el builder).
2. Si hay candidatas, se sugiere **editar la regla existente** (ampliar su patrón para que también cubra el texto nuevo) en lugar de crear una nueva. El usuario puede aceptar, elegir otra candidata o crear una nueva igual.
3. Antes de crear o modificar, se corre una verificación de conflicto/retrocompatibilidad (sección C).
4. Sin candidatas, el comportamiento actual no cambia.

### B. Buscador de reglas similares en Configuración → Reglas

En `RulesTab.tsx` (Configuración → reglas):

1. Una acción para detectar grupos de reglas redundantes: mismo `field`, `amount_sign`, y mismos `set_*` (categoría, kind, entidad, etc.), con un fragmento de texto en común.
2. Para cada grupo propone **un patrón único que contemple a todas**. Decisión del usuario: cuando las reglas no comparten un fragmento claro, el patrón se arma con **alternativas** (`A|B|C`, sin anclas o con las que correspondan), no con un fragmento corto y genérico. Si hay un fragmento común largo y no ambiguo (ej. `CAMUZZIGASPAMPEANA`), se puede usar; si no, alternativas. Las alternativas deben incluir cada variante original, así que el patrón unificado nunca matchea menos que las reglas que reemplaza y muestra qué movimientos matchea.
3. Corre la verificación de conflicto (sección C) y la muestra antes de confirmar.
4. Al confirmar, **las reglas viejas del grupo se borran** y se crea la unificada (decisión del usuario; no se desactivan). Las reglas seed (`origin=seed`) no se tocan ni se incluyen en grupos a borrar.

### C. Verificación de conflicto / retrocompatibilidad (compartida por A y B)

Antes de crear o modificar una regla, se advierte al usuario si:

- El patrón nuevo (o ampliado) capturaría movimientos que hoy clasifica **otra regla** con distinta categoría/kind/signo.
- La regla quedaría tapada por una regla de prioridad más alta (menor número) que ya captura lo mismo.
- Una regla ampliada dejaría de matchear algo que matcheaba antes (la ampliación debe ser superconjunto del patrón original).

Es **advertencia, no bloqueo**: se listan reglas y movimientos afectados y el usuario decide si seguir. Ya existen `POST /rules/preview` y `apply_rule_to_pending`/`reapply`, que son punto de partida para el cálculo de movimientos afectados.

## Objetivos

- Reducir la cantidad de reglas redundantes, hacia adelante (A) y sobre las existentes (B).
- Que ninguna creación/unificación cambie en silencio la clasificación de movimientos ya clasificados.

## No-objetivos

- No cambiar el motor de matching (`services/classifier.py`, orden `(priority, id)`) ni el modelo `ExpRule`.
- No reescribir ni tocar reglas seed.
- No clasificar automáticamente sin confirmación del usuario.
- No unificación automática en segundo plano.

## Anti-objetivos (fallaría aunque "funcione")

- Que una unificación recategorice movimientos manuales o de otras reglas sin avisar.
- Que se borren reglas antes de que el usuario confirme.
- Patrones tan genéricos que capturen comercios no relacionados (ej. `GAS` matcheando `GASTRONOMIA`). La propuesta debe evitar fragmentos demasiado cortos/ambiguos.

## Restricciones

- Stack existente: backend Python (`backend/app/expenses/`), frontend React/TS (`frontend/src/components/expenses/`). `bun`, no `npm`. Tests según `CLAUDE.md` del proyecto.
- Los patrones son regex case-insensitive sobre `field`; `merchant_normalized` usa claves sin espacios/símbolos/acentos en mayúscula.
- Al terminar, actualizar `CONTEXT.md` (páginas, endpoints, features, fecha) según el `CLAUDE.md` del proyecto.
- El borrado de reglas es irreversible en la práctica: la confirmación debe dejar claro cuáles se borran. Existen backups `expenses.backup-*.db`, pero no son parte del flujo.

## Decisiones del usuario

- Son dos funciones distintas (A en Revisar, B en Configuración).
- En A: sugerir editar una regla existente si hay; verificar retrocompatibilidad.
- En B: buscar reglas similares y sugerir un patrón que las contemple.
- Conflictos: advertir antes de crear, sin bloquear.
- Al unificar: borrar las reglas viejas.

## Decisiones tomadas por mí (a validar)

- Seed rules excluidas de la unificación.
- Advertencia en vez de bloqueo ante conflictos (el usuario lo confirmó como "advertirme").
- Reutilizar `preview`/`reapply` como base del cálculo de afectados.

## Dejado al builder

- Algoritmo de similitud y de generación del patrón común (p. ej. subcadena común más larga con mínimo de longitud), umbrales, y cómo evitar falsos positivos.
- Forma de los endpoints nuevos y de la UI (modal, panel, etc.).
- Definición técnica de "retrocompatible" para comprobar que un patrón ampliado es superconjunto del original (puede basarse en movimientos reales en vez de análisis de regex).
- Estrategia de tests.

## Respuestas del chequeo del builder

**Ya respondido por el código**
- `ExpTransaction.rule_id` es FK a `exp_rules.id` (nullable) y `classification_source` ∈ `own_account|rule|manual|default`. `DELETE /rules/{id}` ya pone `rule_id = NULL` en los movimientos. En una unificación, los movimientos de las reglas borradas se **reasignan a la regla unificada** (no quedan en NULL). El borrado de las viejas y la creación de la nueva van en **una sola transacción de DB**.
- Tras unificar solo se reclasifican movimientos pendientes (sin clasificación manual), igual que `apply_rule_to_pending`. Los manuales nunca se tocan.

**Decisiones mías (a revisar)**
- El chequeo de conflicto (C) escanea **todos** los movimientos, no solo los pendientes. Distingue "manual" de "clasificado por otra regla". Se advierte si el patrón nuevo captura movimientos cuya clasificación actual difiere de la de la regla destino.
- Prioridad de la regla unificada: la **mínima** (más alta) del grupo, para no perder precedencia sobre otras reglas.
- En A solo se sugieren candidatas con el **mismo `field`** que usaría la regla nueva.
- En A, al ampliar una regla existente se conservan sus `set_*` actuales; si difieren de lo elegido en el PATCH (entidad, etc.), se muestra la diferencia en la advertencia y gana lo que ya tenía la regla.
- Grupos en B: mismo `field`, `amount_sign` y `set_*`; la prioridad puede diferir.

- Unificación en B: respuesta del usuario a la pregunta del builder = alternativas (`A|B|C`) cuando no hay fragmento común claro. Es siempre seguro (superconjunto de las originales). El builder decide cómo reducir redundancia dentro de las alternativas.
