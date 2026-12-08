# Spec: Correcciones en Simulación de Cartera

## Contexto

La página de simulación (`/simulation`) tiene dos issues a resolver.

---

## Bug 1 — Error al aplicar tasas históricas para períodos largos (ej. 2 años)

### Síntoma

El botón "Aplicar tasas históricas" en `SimulationControls` muestra error cuando el slider de período está en 2 años (24 meses) o más.

### Causa raíz

El endpoint `GET /api/simulation/historical-rates` en
`backend/app/routers/simulation.py` filtra con `Instrument.status == "activo"`,
lo que excluye instrumentos que existían en el pasado pero ya fueron vendidos
(status `"inactivo"` u otro). Con períodos cortos (3–12 meses) esto no se nota,
pero con 2+ años:

1. Muchos instrumentos del período histórico son excluidos del query → los
   `class_by_date[cls]` quedan con muy pocas entradas o vacíos.
2. Con clases que tienen solo 1 snapshot (o ninguno), el cálculo retorna `None`
   para esas tasas, lo que es correcto, pero otras clases con solo 2 snapshots
   muy separados producen tasas aberrantes (ej. 400%) porque la fórmula los trata
   como retornos mensuales cuando en realidad son anuales.
3. Una tasa de 400% → `rate_accion = 4.0` → el input en el frontend muestra
   `400%` y puede fallar la validación o la llamada subsiguiente de simulación.

### Fix requerido

En `backend/app/routers/simulation.py`, función `get_historical_rates`:

**a) Quitar el filtro de status del instrumento.** Se deben incluir TODOS los
instrumentos que tuvieron posiciones en el período histórico, sin importar el
status actual. Cambiar:

```python
# ANTES
.filter(
    MonthlyPosition.custodian_override.is_(None),
    Instrument.status == "activo",
    MonthlyPosition.date >= start_date,
    MonthlyPosition.date <= latest_date,
)
```

```python
# DESPUÉS
.filter(
    MonthlyPosition.custodian_override.is_(None),
    MonthlyPosition.date >= start_date,
    MonthlyPosition.date <= latest_date,
)
```

**b) Calcular retornos sólo entre snapshots verdaderamente consecutivos (1 mes de
diferencia).** Actualmente el código calcula `v1 / v0` para CUALQUIER par
adyacente en la lista, incluso si hay meses sin datos entre ellos. Esto infla
las tasas. Agregar una validación que descarte pares cuya diferencia sea mayor
a ~35 días:

```python
from datetime import timedelta

monthly_factors: list[float] = []
for i in range(1, len(date_values)):
    d0, v0 = date_values[i - 1]
    d1, v1 = date_values[i]
    # Solo comparar snapshots que son aproximadamente 1 mes (≤ 35 días)
    if v0 > 0 and (d1 - d0).days <= 35:
        monthly_factors.append(v1 / v0)
```

**c) Logging de diagnóstico.** Agregar un `print` o log del resultado para
facilitar futuros debugs:

```python
import logging
logger = logging.getLogger(__name__)

# Antes del return final:
logger.info(
    "historical-rates: months_back=%d, dates_found=%d, rates=%s",
    months_back, len(all_dates), rates
)
```

**d) Manejar el caso en que no haya suficientes pares consecutivos.** Si
`monthly_factors` queda vacío (porque todos los pares tenían gaps), devolver
`None` para esa clase (ya está manejado, verificar que sea así).

### Test manual

Hacer `GET /api/simulation/historical-rates?months_back=24` y verificar:
- Las tasas son razonables (entre -50% y +200% anuales).
- No hay 500.
- `months_used` refleja la cantidad real de snapshots encontrados.

---

## Feature: Botón "Calcular" explícito — no recalcular en cada cambio de parámetros

### Comportamiento actual

`useSimulation` re-ejecuta la simulación 400ms después de cada cambio de
`params` (cualquier slider o campo). Esto genera muchas llamadas al backend
mientras el usuario ajusta los parámetros.

### Comportamiento deseado

La simulación **solo se ejecuta cuando**:
1. El componente monta por primera vez (fetch inicial con defaults).
2. El usuario hace click en un botón "Calcular" (visible y prominente).
3. El usuario hace click en "Restaurar defaults" (se aplica y recalcula
   automáticamente).
4. El usuario hace click en "Reintentar" en el error del chart.

### Archivos a modificar

#### `frontend/src/hooks/useSimulation.ts`

Eliminar el `useEffect` que dispara con cada cambio de `params`. Reemplazar por
un patrón manual:

```typescript
import { useState, useCallback, useRef } from 'react';
import {
  fetchSimulation,
  SimulationParams,
  SimulationResult,
  DEFAULT_PARAMS,
} from '../api/simulation';

export function useSimulation() {
  const [params, setParams] = useState<SimulationParams>(DEFAULT_PARAMS);
  const [data, setData] = useState<SimulationResult | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Track if initial fetch was done
  const didInitialFetch = useRef(false);

  const run = useCallback((p: SimulationParams) => {
    setIsLoading(true);
    setError(null);
    fetchSimulation(p)
      .then((result) => {
        setData(result);
        setIsLoading(false);
      })
      .catch((err) => {
        setError(err?.response?.data?.detail ?? err.message ?? 'Error al cargar simulación');
        setIsLoading(false);
      });
  }, []);

  // Initial fetch on mount only
  const initRef = useRef(false);
  if (!initRef.current) {
    initRef.current = true;
    // Schedule after mount
  }

  // Use useEffect only for the initial mount
  // (keep this minimal — just the first load)
  const [, forceRun] = useState(0);

  // Actually: expose a `calculate` function + an `isStale` flag
  const [isStale, setIsStale] = useState(false);

  const updateParams = useCallback((newParams: SimulationParams) => {
    setParams(newParams);
    setIsStale(true);
  }, []);

  const calculate = useCallback((overrideParams?: SimulationParams) => {
    const p = overrideParams ?? params;
    setParams(p);
    setIsStale(false);
    run(p);
  }, [params, run]);

  const resetDefaults = useCallback(() => {
    setParams(DEFAULT_PARAMS);
    setIsStale(false);
    run(DEFAULT_PARAMS);
  }, [run]);

  return {
    data,
    isLoading,
    error,
    params,
    isStale,
    setParams: updateParams,
    calculate,
    resetDefaults,
  };
}
```

**Nota importante**: el fetch inicial debe seguir ocurriendo al montar. Usar
un `useEffect([], [])` (deps vacías) que llame `run(DEFAULT_PARAMS)`.

#### `frontend/src/pages/SimulationPage.tsx`

- Importar `isStale` y `calculate` de `useSimulation`.
- Agregar un botón "Calcular" prominente en el header (o al pie de los controls).
- Pasar `onCalculate={calculate}` como prop a `SimulationControls`.
- El botón "Reintentar" del chart debe llamar `calculate()` en vez de `setParams({ ...params })`.

Sugerencia de ubicación del botón: al pie de la columna izquierda (controls),
después de "Restaurar defaults", con estilo `btn-primary` para que sea visual-
mente distinto. Mostrar un indicador visual cuando `isStale === true` (ej. borde
o texto que diga "Parámetros modificados · Presioná Calcular").

#### `frontend/src/components/SimulationControls.tsx`

- Recibir prop `onCalculate: () => void`.
- El botón "Calcular" va al fondo del panel, estilo `btn-primary`, siempre visible.
- El botón "Restaurar defaults" llama a `onReset` (que ya recalcula en el hook).

### UX importante

- Mientras `isStale === true`, el chart/summary muestran los resultados previos
  (no spinner) — solo se muestra el estado de "desactualizado" cerca del botón.
- Cuando la simulación está corriendo (`isLoading`), deshabilitar el botón y
  mostrar spinner en él.

---

## Resumen de archivos a tocar

| Archivo | Cambio |
|---|---|
| `backend/app/routers/simulation.py` | Quitar filtro `status == "activo"` en historical-rates + validar gaps entre snapshots |
| `frontend/src/hooks/useSimulation.ts` | Cambiar a fetch manual con `calculate()` + flag `isStale` |
| `frontend/src/pages/SimulationPage.tsx` | Agregar botón Calcular + pasar props |
| `frontend/src/components/SimulationControls.tsx` | Recibir y mostrar botón Calcular |

## Workflow de verificación

```bash
# Backend
cd backend
python -c "import ast; ast.parse(open('app/routers/simulation.py').read()); print('OK')"

# Frontend
cd frontend
bun run typecheck
```
