# Simulación de Cartera — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a `/simulacion` page that projects portfolio value deterministically into the future, with user-configurable monthly contribution and per-class annual rates.

**Architecture:** FastAPI endpoint reads latest MonthlyPosition snapshot, classifies instruments into 5 classes (renta_fija / accion / fii / fundo / internacional), and projects month-by-month with fixed proportions. Frontend renders controls + stacked area chart + KPI summary in a two-column layout. No TanStack Query — codebase uses axios + useState/useEffect directly.

**Tech Stack:** FastAPI, SQLAlchemy (SQLite), React 18, TypeScript, Recharts 3, Tailwind CSS, axios, lucide-react

---

## File Map

| File | Action | Responsibility |
|------|--------|----------------|
| `backend/app/routers/simulation.py` | CREATE | `GET /api/simulation` — snapshot read + projection logic |
| `backend/app/main.py` | MODIFY | Register simulation router |
| `frontend/src/utils/formatters.ts` | MODIFY | Add `internacional` to `INSTRUMENT_TYPE_COLORS` |
| `frontend/src/api/simulation.ts` | CREATE | Types + axios call to `/api/simulation` |
| `frontend/src/hooks/useSimulation.ts` | CREATE | State, params, 400ms debounce, fetch |
| `frontend/src/components/SimulationControls.tsx` | CREATE | Slider + inputs panel (left column) |
| `frontend/src/components/SimulationChart.tsx` | CREATE | Stacked AreaChart + total Line (Recharts) |
| `frontend/src/components/SimulationSummary.tsx` | CREATE | 4 KPI cards above chart |
| `frontend/src/pages/SimulationPage.tsx` | CREATE | Two-column layout composing the above |
| `frontend/src/App.tsx` | MODIFY | Add `/simulacion` route |
| `frontend/src/components/layout/Sidebar.tsx` | MODIFY | Add Simulación nav item |
| `CONTEXT.md` | MODIFY | Document new page + endpoint |
| `PLAN.md` | MODIFY | Mark Simulación as completed |
| `specs/pending/simulacion-portfolio.txt` | MOVE | → `specs/done/simulacion-portfolio.txt` |

---

## Task 1: Backend — `GET /api/simulation`

**Files:**
- Create: `backend/app/routers/simulation.py`
- Modify: `backend/app/main.py`

### Key facts before coding
- `MonthlyPosition` fields relevant: `instrument_id`, `date`, `balance_brl`, `balance_usd`, `usd_rate`, `custodian_override`
- BRL value logic: use `balance_brl` if not None; else `balance_usd * usd_rate` (for USD instruments); else 0.
- Filter `custodian_override.is_(None)` to avoid double-counting cross-custodian rows (same pattern as `positions.py:_latest_positions_subquery`).
- International class: `Instrument.custodian in ("XP_INTERNATIONAL", "XP_INTERNACIONAL")` — regardless of type.
- Other classes by `Instrument.type`: `renta_fija`, `accion`, `fii`, `fundo`.
- `dateutil.relativedelta` is already a dependency (used in `positions.py`).
- FastAPI Query with `ge`/`le` constraints auto-returns 422 for out-of-range values.

- [ ] **Step 1.1 — Create `backend/app/routers/simulation.py`**

```python
from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session
from sqlalchemy import func
from datetime import date
from dateutil.relativedelta import relativedelta
from app.database import get_db
from app.models.monthly_position import MonthlyPosition
from app.models.instrument import Instrument

router = APIRouter(prefix="/api/simulation", tags=["simulation"])

INTERNATIONAL_CUSTODIANS = {"XP_INTERNATIONAL", "XP_INTERNACIONAL"}


def _classify(instrument: Instrument) -> str | None:
    if instrument.custodian in INTERNATIONAL_CUSTODIANS:
        return "internacional"
    if instrument.type in ("renta_fija", "accion", "fii", "fundo"):
        return instrument.type
    return None


def _brl_value(pos: MonthlyPosition) -> float:
    if pos.balance_brl is not None:
        return pos.balance_brl
    if pos.balance_usd is not None and pos.usd_rate is not None:
        return pos.balance_usd * pos.usd_rate
    return 0.0


@router.get("")
def get_simulation(
    horizon_months: int = Query(60, ge=1, le=120),
    monthly_contribution_brl: float = Query(0.0, ge=0),
    rate_renta_fija: float = Query(0.13, ge=0, le=10),
    rate_accion: float = Query(0.12, ge=0, le=10),
    rate_fii: float = Query(0.10, ge=0, le=10),
    rate_fundo: float = Query(0.11, ge=0, le=10),
    rate_internacional: float = Query(0.10, ge=0, le=10),
    db: Session = Depends(get_db),
):
    # Subquery: latest date per instrument (ignore custodian_override rows)
    max_date_sub = (
        db.query(
            MonthlyPosition.instrument_id.label("iid"),
            func.max(MonthlyPosition.date).label("mdate"),
        )
        .filter(MonthlyPosition.custodian_override.is_(None))
        .group_by(MonthlyPosition.instrument_id)
        .subquery()
    )

    rows = (
        db.query(MonthlyPosition, Instrument)
        .join(Instrument, MonthlyPosition.instrument_id == Instrument.id)
        .join(
            max_date_sub,
            (MonthlyPosition.instrument_id == max_date_sub.c.iid)
            & (MonthlyPosition.date == max_date_sub.c.mdate),
        )
        .filter(
            MonthlyPosition.custodian_override.is_(None),
            Instrument.status == "activo",
        )
        .all()
    )

    classes = ["renta_fija", "accion", "fii", "fundo", "internacional"]
    class_values: dict[str, float] = {c: 0.0 for c in classes}
    snapshot_date: date | None = None

    for pos, inst in rows:
        cls = _classify(inst)
        if cls is None:
            continue
        class_values[cls] += _brl_value(pos)
        if snapshot_date is None or pos.date > snapshot_date:
            snapshot_date = pos.date

    total_initial = sum(class_values.values())
    ref_date = snapshot_date or date.today()

    if total_initial == 0:
        return {
            "snapshot_date": ref_date.isoformat(),
            "initial_total_brl": 0.0,
            "data": [],
        }

    proportions = {c: class_values[c] / total_initial for c in classes}

    annual_rates = {
        "renta_fija": rate_renta_fija,
        "accion": rate_accion,
        "fii": rate_fii,
        "fundo": rate_fundo,
        "internacional": rate_internacional,
    }
    monthly_rates = {c: (1 + annual_rates[c]) ** (1 / 12) - 1 for c in classes}

    current = {c: class_values[c] for c in classes}
    data = [
        {
            "month": 0,
            "date": f"{ref_date.year}-{ref_date.month:02d}",
            "total": round(total_initial, 2),
            **{c: round(current[c], 2) for c in classes},
        }
    ]

    for i in range(1, horizon_months + 1):
        next_date = ref_date + relativedelta(months=i)
        for c in classes:
            current[c] = (
                current[c] * (1 + monthly_rates[c])
                + monthly_contribution_brl * proportions[c]
            )
        data.append(
            {
                "month": i,
                "date": f"{next_date.year}-{next_date.month:02d}",
                "total": round(sum(current.values()), 2),
                **{c: round(current[c], 2) for c in classes},
            }
        )

    return {
        "snapshot_date": ref_date.isoformat(),
        "initial_total_brl": round(total_initial, 2),
        "data": data,
    }
```

- [ ] **Step 1.2 — Register router in `backend/app/main.py`**

Add after the `ticker` import block:
```python
from app.routers import simulation
```

Add after `app.include_router(ticker.router)`:
```python
app.include_router(simulation.router)
```

- [ ] **Step 1.3 — Smoke test the endpoint**

With backend running (`cd backend && uvicorn app.main:app --reload`):
```bash
# Should return 200 with 13 data points (month 0..12)
curl "http://localhost:8000/api/simulation?horizon_months=12" | python3 -m json.tool | head -30

# Should return 422
curl -s -o /dev/null -w "%{http_code}" "http://localhost:8000/api/simulation?horizon_months=0"

# Should return 422
curl -s -o /dev/null -w "%{http_code}" "http://localhost:8000/api/simulation?horizon_months=121"
```

Expected for the 12-month call:
```json
{
  "snapshot_date": "2026-05-01",
  "initial_total_brl": <non-zero>,
  "data": [ ...13 items... ]
}
```

- [ ] **Step 1.4 — Verify rate=0 gives constant values**

```bash
curl "http://localhost:8000/api/simulation?horizon_months=12&rate_renta_fija=0&rate_accion=0&rate_fii=0&rate_fundo=0&rate_internacional=0&monthly_contribution_brl=0" | python3 -c "
import json, sys
d = json.load(sys.stdin)
data = d['data']
print('Month 0 total:', data[0]['total'])
print('Month 12 total:', data[12]['total'])
print('Constant?', abs(data[0]['total'] - data[12]['total']) < 0.01)
"
```

Expected: `Constant? True`

- [ ] **Step 1.5 — Commit**

```bash
git add backend/app/routers/simulation.py backend/app/main.py
git commit -m "feat(simulation): add GET /api/simulation endpoint with deterministic projection"
```

---

## Task 2: Frontend — Colors + API Module

**Files:**
- Modify: `frontend/src/utils/formatters.ts`
- Create: `frontend/src/api/simulation.ts`

- [ ] **Step 2.1 — Add `internacional` to `INSTRUMENT_TYPE_COLORS` in `frontend/src/utils/formatters.ts`**

In the `INSTRUMENT_TYPE_COLORS` object (currently ends after `outro`), add:
```typescript
  internacional: '#6366f1',
```

Full updated object should look like:
```typescript
export const INSTRUMENT_TYPE_COLORS: Record<string, string> = {
  renta_fija: '#3b82f6',
  accion: '#10b981',
  fii: '#f59e0b',
  fundo: '#8b5cf6',
  previdencia: '#06b6d4',
  prestamos: '#ec4899',
  saving: '#14b8a6',
  fgts: '#84cc16',
  outro: '#6b7280',
  internacional: '#6366f1',
};
```

- [ ] **Step 2.2 — Create `frontend/src/api/simulation.ts`**

```typescript
import client from './client';

export interface SimulationParams {
  horizon_months: number;
  monthly_contribution_brl: number;
  rate_renta_fija: number;
  rate_accion: number;
  rate_fii: number;
  rate_fundo: number;
  rate_internacional: number;
}

export interface SimulationDataPoint {
  month: number;
  date: string;
  total: number;
  renta_fija: number;
  accion: number;
  fii: number;
  fundo: number;
  internacional: number;
}

export interface SimulationResult {
  snapshot_date: string;
  initial_total_brl: number;
  data: SimulationDataPoint[];
}

export const DEFAULT_PARAMS: SimulationParams = {
  horizon_months: 60,
  monthly_contribution_brl: 0,
  rate_renta_fija: 0.13,
  rate_accion: 0.12,
  rate_fii: 0.10,
  rate_fundo: 0.11,
  rate_internacional: 0.10,
};

export const CLASS_LABELS: Record<string, string> = {
  renta_fija: 'Renta Fija',
  accion: 'Ações / ETFs',
  fii: 'FIIs',
  fundo: 'Fondos',
  internacional: 'Internacional',
};

export async function fetchSimulation(params: SimulationParams): Promise<SimulationResult> {
  const res = await client.get('/api/simulation', { params });
  return res.data;
}
```

- [ ] **Step 2.3 — Typecheck**

```bash
cd frontend && bun run typecheck
```

Expected: no errors.

- [ ] **Step 2.4 — Commit**

```bash
git add frontend/src/utils/formatters.ts frontend/src/api/simulation.ts
git commit -m "feat(simulation): add simulation API module and internacional color"
```

---

## Task 3: Frontend Hook — `useSimulation`

**Files:**
- Create: `frontend/src/hooks/useSimulation.ts`

The hook manages params state, debounces changes by 400ms before fetching, and exposes loading/error/data.

- [ ] **Step 3.1 — Create `frontend/src/hooks/useSimulation.ts`**

```typescript
import { useState, useEffect, useRef } from 'react';
import {
  fetchSimulation,
  SimulationParams,
  SimulationResult,
  DEFAULT_PARAMS,
} from '../api/simulation';

export function useSimulation() {
  const [params, setParams] = useState<SimulationParams>(DEFAULT_PARAMS);
  const [data, setData] = useState<SimulationResult | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    if (timerRef.current) clearTimeout(timerRef.current);
    timerRef.current = setTimeout(() => {
      setIsLoading(true);
      setError(null);
      fetchSimulation(params)
        .then((result) => {
          setData(result);
          setIsLoading(false);
        })
        .catch((err) => {
          setError(err?.response?.data?.detail ?? err.message ?? 'Error loading simulation');
          setIsLoading(false);
        });
    }, 400);
    return () => {
      if (timerRef.current) clearTimeout(timerRef.current);
    };
  }, [params]);

  const resetDefaults = () => setParams(DEFAULT_PARAMS);

  return { data, isLoading, error, params, setParams, resetDefaults };
}
```

- [ ] **Step 3.2 — Typecheck**

```bash
cd frontend && bun run typecheck
```

Expected: no errors.

- [ ] **Step 3.3 — Commit**

```bash
git add frontend/src/hooks/useSimulation.ts
git commit -m "feat(simulation): add useSimulation hook with 400ms debounce"
```

---

## Task 4: Frontend Component — `SimulationControls`

**Files:**
- Create: `frontend/src/components/SimulationControls.tsx`

Panel with: horizon slider, monthly contribution input, 5 rate inputs, reset button.
Color dots next to rate labels match `INSTRUMENT_TYPE_COLORS`.

- [ ] **Step 4.1 — Create `frontend/src/components/SimulationControls.tsx`**

```tsx
import { INSTRUMENT_TYPE_COLORS } from '../utils/formatters';
import { SimulationParams, DEFAULT_PARAMS, CLASS_LABELS } from '../api/simulation';

const RATE_CLASSES = ['renta_fija', 'accion', 'fii', 'fundo', 'internacional'] as const;

function formatHorizonLabel(months: number): string {
  const years = Math.floor(months / 12);
  const rem = months % 12;
  if (rem === 0) return years === 1 ? '1 año' : `${years} años`;
  if (years === 0) return `${rem} meses`;
  return `${years} año${years > 1 ? 's' : ''} ${rem} mes${rem > 1 ? 'es' : ''}`;
}

function formatBRLInput(value: number): string {
  if (value === 0) return '';
  return value.toLocaleString('pt-BR');
}

interface Props {
  params: SimulationParams;
  onChange: (params: SimulationParams) => void;
  onReset: () => void;
}

export default function SimulationControls({ params, onChange, onReset }: Props) {
  const setField = <K extends keyof SimulationParams>(key: K, val: SimulationParams[K]) =>
    onChange({ ...params, [key]: val });

  return (
    <div className="card space-y-6 w-full">
      {/* Horizonte temporal */}
      <div className="space-y-2">
        <div className="flex items-center justify-between">
          <label className="text-xs font-semibold text-slate-500 uppercase tracking-wide">
            Horizonte
          </label>
          <span className="text-sm font-semibold text-slate-800 dark:text-slate-200">
            {formatHorizonLabel(params.horizon_months)}
          </span>
        </div>
        <input
          type="range"
          min={12}
          max={120}
          step={1}
          value={params.horizon_months}
          onChange={(e) => setField('horizon_months', Number(e.target.value))}
          className="w-full accent-indigo-600"
        />
        <div className="flex justify-between text-xs text-slate-400">
          {[12, 24, 36, 60, 84, 120].map((m) => (
            <button
              key={m}
              type="button"
              onClick={() => setField('horizon_months', m)}
              className="hover:text-indigo-600 transition-colors"
            >
              {m / 12}a
            </button>
          ))}
        </div>
      </div>

      {/* Aporte mensual */}
      <div className="space-y-1.5">
        <label className="text-xs font-semibold text-slate-500 uppercase tracking-wide">
          Aporte mensual
        </label>
        <div className="relative">
          <span className="absolute left-3 top-1/2 -translate-y-1/2 text-sm text-slate-400">R$</span>
          <input
            type="number"
            min={0}
            step={100}
            value={params.monthly_contribution_brl || ''}
            placeholder="0"
            onChange={(e) => setField('monthly_contribution_brl', Number(e.target.value) || 0)}
            className="input pl-9 w-full"
          />
        </div>
      </div>

      {/* Tasas de retorno */}
      <div className="space-y-3">
        <label className="text-xs font-semibold text-slate-500 uppercase tracking-wide">
          Retorno anual por clase
        </label>
        {RATE_CLASSES.map((cls) => {
          const rateKey = `rate_${cls}` as keyof SimulationParams;
          const pctValue = Math.round((params[rateKey] as number) * 1000) / 10;
          return (
            <div key={cls} className="flex items-center gap-2">
              <span
                className="w-2.5 h-2.5 rounded-full shrink-0"
                style={{ backgroundColor: INSTRUMENT_TYPE_COLORS[cls] }}
              />
              <label className="text-sm text-slate-600 dark:text-slate-300 flex-1 min-w-0 truncate">
                {CLASS_LABELS[cls]}
              </label>
              <div className="flex items-center gap-1">
                <input
                  type="number"
                  min={0}
                  max={50}
                  step={0.5}
                  value={pctValue}
                  onChange={(e) => setField(rateKey, Number(e.target.value) / 100)}
                  className="input w-16 text-right py-1 text-sm"
                />
                <span className="text-sm text-slate-400">%</span>
              </div>
            </div>
          );
        })}
      </div>

      {/* Reset */}
      <button
        type="button"
        onClick={onReset}
        className="w-full btn-secondary text-sm"
      >
        Restaurar defaults
      </button>
    </div>
  );
}
```

- [ ] **Step 4.2 — Typecheck**

```bash
cd frontend && bun run typecheck
```

Expected: no errors.

- [ ] **Step 4.3 — Commit**

```bash
git add frontend/src/components/SimulationControls.tsx
git commit -m "feat(simulation): add SimulationControls panel component"
```

---

## Task 5: Frontend Component — `SimulationChart`

**Files:**
- Create: `frontend/src/components/SimulationChart.tsx`

Stacked AreaChart with 5 class areas + dashed Line for total. Custom tooltip and abbreviated Y-axis.

- [ ] **Step 5.1 — Create `frontend/src/components/SimulationChart.tsx`**

```tsx
import {
  AreaChart, Area, XAxis, YAxis, CartesianGrid, Tooltip,
  Legend, ResponsiveContainer, Line, ComposedChart,
} from 'recharts';
import { INSTRUMENT_TYPE_COLORS } from '../utils/formatters';
import { SimulationDataPoint, CLASS_LABELS } from '../api/simulation';
import { SkeletonBlock } from './ui/SkeletonLoader';

const CLASSES = ['renta_fija', 'accion', 'fii', 'fundo', 'internacional'] as const;

function formatBRLAbbrev(value: number): string {
  if (value >= 1_000_000) return `R$ ${(value / 1_000_000).toFixed(1)}M`;
  if (value >= 1_000) return `R$ ${(value / 1_000).toFixed(0)}k`;
  return `R$ ${value.toFixed(0)}`;
}

function formatDate(dateStr: string): string {
  const [year, month] = dateStr.split('-');
  const monthNames = ['Jan', 'Fev', 'Mar', 'Abr', 'Mai', 'Jun', 'Jul', 'Ago', 'Set', 'Out', 'Nov', 'Dez'];
  return `${monthNames[parseInt(month) - 1]} ${year.slice(2)}`;
}

function CustomTooltip({ active, payload, label }: any) {
  if (!active || !payload?.length) return null;
  const total = payload.find((p: any) => p.dataKey === 'total');
  const classes = payload.filter((p: any) => p.dataKey !== 'total');
  return (
    <div className="bg-white dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-xl p-3 shadow-lg text-xs space-y-1">
      <p className="font-semibold text-slate-700 dark:text-slate-200 mb-2">{formatDate(label)}</p>
      {classes.map((p: any) => (
        <div key={p.dataKey} className="flex items-center justify-between gap-4">
          <div className="flex items-center gap-1.5">
            <span className="w-2 h-2 rounded-full" style={{ backgroundColor: p.fill }} />
            <span className="text-slate-600 dark:text-slate-300">{CLASS_LABELS[p.dataKey]}</span>
          </div>
          <span className="font-mono text-slate-800 dark:text-slate-100">{formatBRLAbbrev(p.value)}</span>
        </div>
      ))}
      {total && (
        <div className="flex items-center justify-between gap-4 border-t border-slate-200 dark:border-slate-700 pt-1 mt-1">
          <span className="font-semibold text-slate-700 dark:text-slate-200">Total</span>
          <span className="font-mono font-bold text-slate-900 dark:text-white">{formatBRLAbbrev(total.value)}</span>
        </div>
      )}
    </div>
  );
}

interface Props {
  data: SimulationDataPoint[];
  isLoading: boolean;
  error: string | null;
  onRetry: () => void;
}

export default function SimulationChart({ data, isLoading, error, onRetry }: Props) {
  if (isLoading) {
    return (
      <div className="card space-y-3">
        <SkeletonBlock className="h-6 w-1/3" />
        <SkeletonBlock className="h-72 w-full" />
      </div>
    );
  }

  if (error) {
    return (
      <div className="card flex flex-col items-center justify-center gap-3 py-12">
        <p className="text-rose-500 text-sm">{error}</p>
        <button onClick={onRetry} className="btn-secondary text-sm">Reintentar</button>
      </div>
    );
  }

  // Show tick every 12 months
  const tickIndices = new Set(data.filter((d) => d.month % 12 === 0).map((d) => d.date));

  return (
    <div className="card">
      <ResponsiveContainer width="100%" height={380}>
        <ComposedChart data={data} margin={{ top: 10, right: 20, left: 10, bottom: 5 }}>
          <defs>
            {CLASSES.map((cls) => (
              <linearGradient key={cls} id={`sim_grad_${cls}`} x1="0" y1="0" x2="0" y2="1">
                <stop offset="5%" stopColor={INSTRUMENT_TYPE_COLORS[cls]} stopOpacity={0.7} />
                <stop offset="95%" stopColor={INSTRUMENT_TYPE_COLORS[cls]} stopOpacity={0.35} />
              </linearGradient>
            ))}
          </defs>
          <CartesianGrid strokeDasharray="3 3" stroke="#e5e7eb" />
          <XAxis
            dataKey="date"
            tickFormatter={(v) => (tickIndices.has(v) ? formatDate(v) : '')}
            tick={{ fontSize: 11, fill: '#9ca3af' }}
            interval={0}
          />
          <YAxis
            tickFormatter={formatBRLAbbrev}
            tick={{ fontSize: 11, fill: '#9ca3af' }}
            width={80}
          />
          <Tooltip content={<CustomTooltip />} />
          <Legend
            iconSize={10}
            formatter={(v) => (
              <span style={{ fontSize: 12, color: '#6b7280' }}>
                {v === 'total' ? 'Total' : CLASS_LABELS[v] ?? v}
              </span>
            )}
          />
          {CLASSES.map((cls) => (
            <Area
              key={cls}
              type="monotone"
              dataKey={cls}
              name={cls}
              stackId="stack"
              stroke={INSTRUMENT_TYPE_COLORS[cls]}
              fill={`url(#sim_grad_${cls})`}
              strokeWidth={1}
              dot={false}
              activeDot={{ r: 3 }}
            />
          ))}
          <Line
            type="monotone"
            dataKey="total"
            name="total"
            stroke="#94a3b8"
            strokeDasharray="5 3"
            strokeWidth={2}
            dot={false}
            activeDot={{ r: 4 }}
          />
        </ComposedChart>
      </ResponsiveContainer>
    </div>
  );
}
```

- [ ] **Step 5.2 — Typecheck**

```bash
cd frontend && bun run typecheck
```

Expected: no errors.

- [ ] **Step 5.3 — Commit**

```bash
git add frontend/src/components/SimulationChart.tsx
git commit -m "feat(simulation): add SimulationChart stacked area chart component"
```

---

## Task 6: Frontend Component — `SimulationSummary`

**Files:**
- Create: `frontend/src/components/SimulationSummary.tsx`

4 KPI cards: final value, total contributed, estimated gain, implied CAGR.

- [ ] **Step 6.1 — Create `frontend/src/components/SimulationSummary.tsx`**

```tsx
import { SimulationResult, SimulationParams } from '../api/simulation';
import { SkeletonCard } from './ui/SkeletonLoader';

function fmtBRL(value: number): string {
  return new Intl.NumberFormat('pt-BR', {
    style: 'currency',
    currency: 'BRL',
    minimumFractionDigits: 0,
    maximumFractionDigits: 0,
  }).format(value);
}

interface Props {
  result: SimulationResult | null;
  params: SimulationParams;
  isLoading: boolean;
}

export default function SimulationSummary({ result, params, isLoading }: Props) {
  if (isLoading || !result || result.data.length === 0) {
    return (
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-4">
        {[0, 1, 2, 3].map((i) => <SkeletonCard key={i} />)}
      </div>
    );
  }

  const lastPoint = result.data[result.data.length - 1];
  const finalValue = lastPoint.total;
  const totalContributed = params.monthly_contribution_brl * params.horizon_months;
  const gain = finalValue - result.initial_total_brl - totalContributed;
  const years = params.horizon_months / 12;
  const cagr =
    result.initial_total_brl > 0
      ? Math.pow(finalValue / result.initial_total_brl, 1 / years) - 1
      : 0;

  const isGainPositive = gain >= 0;

  return (
    <div className="grid grid-cols-2 lg:grid-cols-4 gap-4">
      <div className="card">
        <p className="text-xs font-medium text-slate-500 uppercase tracking-wide">Valor final</p>
        <p className="text-2xl font-bold mt-2 text-slate-900 dark:text-white">{fmtBRL(finalValue)}</p>
      </div>

      <div className="card">
        <p className="text-xs font-medium text-slate-500 uppercase tracking-wide">Total aportado</p>
        <p className="text-2xl font-bold mt-2 text-slate-900 dark:text-white">{fmtBRL(totalContributed)}</p>
      </div>

      <div className="card">
        <p className="text-xs font-medium text-slate-500 uppercase tracking-wide">Ganancia estimada</p>
        <p className={`text-2xl font-bold mt-2 ${isGainPositive ? 'text-emerald-600 dark:text-emerald-400' : 'text-rose-500 dark:text-rose-400'}`}>
          {isGainPositive ? '+' : ''}{fmtBRL(gain)}
        </p>
      </div>

      <div className="card">
        <p className="text-xs font-medium text-slate-500 uppercase tracking-wide">CAGR implícito</p>
        <p className={`text-2xl font-bold mt-2 ${cagr >= 0 ? 'text-emerald-600 dark:text-emerald-400' : 'text-rose-500 dark:text-rose-400'}`}>
          {(cagr * 100).toFixed(1)}%
        </p>
        <p className="text-xs text-slate-400 mt-1">anual compuesto</p>
      </div>
    </div>
  );
}
```

- [ ] **Step 6.2 — Typecheck**

```bash
cd frontend && bun run typecheck
```

Expected: no errors.

- [ ] **Step 6.3 — Commit**

```bash
git add frontend/src/components/SimulationSummary.tsx
git commit -m "feat(simulation): add SimulationSummary KPI cards component"
```

---

## Task 7: Frontend Page + Routing + Sidebar

**Files:**
- Create: `frontend/src/pages/SimulationPage.tsx`
- Modify: `frontend/src/App.tsx`
- Modify: `frontend/src/components/layout/Sidebar.tsx`

- [ ] **Step 7.1 — Create `frontend/src/pages/SimulationPage.tsx`**

```tsx
import { useSimulation } from '../hooks/useSimulation';
import SimulationControls from '../components/SimulationControls';
import SimulationChart from '../components/SimulationChart';
import SimulationSummary from '../components/SimulationSummary';

export default function SimulationPage() {
  const { data, isLoading, error, params, setParams, resetDefaults } = useSimulation();

  function handleRetry() {
    setParams({ ...params });
  }

  const snapshotLabel = data?.snapshot_date
    ? (() => {
        const [y, m] = data.snapshot_date.split('-');
        const months = ['Jan', 'Fev', 'Mar', 'Abr', 'Mai', 'Jun', 'Jul', 'Ago', 'Set', 'Out', 'Nov', 'Dez'];
        return `${months[parseInt(m) - 1]} ${y}`;
      })()
    : '—';

  return (
    <div className="space-y-6">
      {/* Header */}
      <div>
        <h1 className="text-xl font-bold text-slate-900 dark:text-white">Simulación de Cartera</h1>
        <p className="text-sm text-slate-500 mt-0.5">Snapshot: {snapshotLabel}</p>
      </div>

      {/* Two-column layout */}
      <div className="flex flex-col md:flex-row gap-6 items-start">
        {/* Left: controls */}
        <div className="w-full md:w-72 shrink-0">
          <SimulationControls params={params} onChange={setParams} onReset={resetDefaults} />
        </div>

        {/* Right: summary + chart */}
        <div className="flex-1 min-w-0 space-y-4">
          <SimulationSummary result={data} params={params} isLoading={isLoading} />
          <SimulationChart
            data={data?.data ?? []}
            isLoading={isLoading}
            error={error}
            onRetry={handleRetry}
          />
        </div>
      </div>
    </div>
  );
}
```

- [ ] **Step 7.2 — Add route in `frontend/src/App.tsx`**

Add import at the top with other page imports:
```tsx
import SimulationPage from './pages/SimulationPage';
```

Add route inside `<Route path="/" element={<Layout />}>` after the `equity-trades` route:
```tsx
<Route path="simulacion" element={<SimulationPage />} />
```

- [ ] **Step 7.3 — Add nav item in `frontend/src/components/layout/Sidebar.tsx`**

The current `NAV_ITEMS` array ends with the `equity-trades` and `transactions` entries. Add `Simulación` after `equity-trades`:

In the `NAV_ITEMS` array, after `{ to: '/equity-trades', label: 'Operaciones', Icon: TrendingUp }`, add:
```tsx
{ to: '/simulacion', label: 'Simulación', Icon: LineChart },
```

Import `LineChart` from lucide-react at the top:
```tsx
import {
  LayoutDashboard, Briefcase, CalendarDays, BarChart2,
  Landmark, ArrowLeftRight, Settings2, ChevronLeft, ChevronRight, TrendingUp, Globe, LineChart,
} from 'lucide-react';
```

- [ ] **Step 7.4 — Typecheck**

```bash
cd frontend && bun run typecheck
```

Expected: no errors.

- [ ] **Step 7.5 — Commit**

```bash
git add frontend/src/pages/SimulationPage.tsx frontend/src/App.tsx frontend/src/components/layout/Sidebar.tsx
git commit -m "feat(simulation): add SimulationPage, route /simulacion, and sidebar nav item"
```

---

## Task 8: Smoke Tests + Docs + Spec Move

**Files:**
- Modify: `CONTEXT.md`
- Modify: `PLAN.md`
- Move: `specs/pending/simulacion-portfolio.txt` → `specs/done/simulacion-portfolio.txt`

- [ ] **Step 8.1 — Full smoke test checklist**

With both servers running:
- Backend: `cd backend && uvicorn app.main:app --reload`
- Frontend: `cd frontend && bun dev`

Run each check and tick off:

```
[ ] curl "http://localhost:8000/api/simulation?horizon_months=12" returns 200, 13 data points
[ ] curl "http://localhost:8000/api/simulation?horizon_months=0" returns 422
[ ] Navigate to http://localhost:5173/simulacion — loads without console errors
[ ] Sidebar shows "Simulación" link, navigates correctly
[ ] Header shows correct snapshot date (matches latest MonthlyPosition)
[ ] 4 KPI cards visible with non-zero values
[ ] Stacked area chart renders with 5 colored areas + dashed total line
[ ] Change horizon slider: 60 → 120 months — chart extends, final value updates
[ ] Change rate renta_fija to 0% — blue area flattens
[ ] Set aporte mensual = R$ 10.000 — final value grows vs R$ 0
[ ] "Restaurar defaults" button resets all inputs
[ ] Tooltip on chart hover shows 5 class values + total in BRL format
[ ] CAGR card: verify manually with calculator (e.g. 60 months, 12% accion-only → ~12% CAGR)
[ ] No errors in browser console
[ ] No errors in backend logs
```

- [ ] **Step 8.2 — Update `CONTEXT.md`**

In the "Páginas del Frontend" section, add:

```markdown
### `/simulacion` — Simulación de Cartera
Proyección determinística del portfolio a futuro con inputs configurables. Layout dos columnas: panel de controles (izquierda) + resumen KPI + gráfico de áreas apiladas (derecha). Clases: renta_fija, accion, fii, fundo, internacional. Sin TanStack Query — usa axios + useState/useEffect con debounce de 400ms.
```

In the "Endpoints Implementados" section, add:

```markdown
| GET | `/api/simulation` | Proyección determinística. Params: `horizon_months` (1-120), `monthly_contribution_brl`, `rate_renta_fija`, `rate_accion`, `rate_fii`, `rate_fundo`, `rate_internacional`. Clasifica instrumentos por tipo y custodian (XP_INTERNATIONAL→internacional). Response: `{ snapshot_date, initial_total_brl, data: SimulationDataPoint[] }` |
```

Update the "Features Implementados" section (or equivalent) to include `Simulación de Cartera`.

Update the date at the top of the file.

- [ ] **Step 8.3 — Update `PLAN.md`**

Mark "Simulación de Cartera" as ✅ completed.

- [ ] **Step 8.4 — Move spec file**

```bash
mkdir -p /Users/nicolas/Documents/Code/InvestmentTracker/specs/done
mv /Users/nicolas/Documents/Code/InvestmentTracker/specs/pending/simulacion-portfolio.txt \
   /Users/nicolas/Documents/Code/InvestmentTracker/specs/done/simulacion-portfolio.txt
```

- [ ] **Step 8.5 — Lint**

```bash
cd frontend && bun run lint
```

Fix any reported issues.

- [ ] **Step 8.6 — Final commit**

```bash
git add CONTEXT.md PLAN.md specs/done/simulacion-portfolio.txt
git rm specs/pending/simulacion-portfolio.txt
git commit -m "feat(simulation): add portfolio future projection page

- GET /api/simulation: deterministic projection with 5 asset classes
- SimulationControls: horizon slider, contribution input, 5 rate inputs
- SimulationChart: stacked AreaChart (Recharts) + dashed total line
- SimulationSummary: 4 KPI cards (final value, contributed, gain, CAGR)
- /simulacion route and sidebar nav item
- Docs and spec updated"
```

---

## Self-Review Against Spec

| Spec requirement | Covered by |
|-----------------|------------|
| Endpoint `GET /api/simulation` with all 6 params | Task 1 |
| 422 for `horizon_months` outside [1,120] | Task 1 — FastAPI `ge=1, le=120` |
| Month 0 = current snapshot | Task 1 — first data point is unmodified values |
| Rate=0 → constant values | Task 1 — verified in smoke test 1.4 |
| Rate=12% month 12 ≈ initial×1.12 | Verified by math; monthly compounding gives ~12.00% annual |
| Proportional contribution distribution | Task 1 — `monthly_contribution_brl * proportions[c]` |
| `useSimulation` hook with `params`, `setParams`, `data`, `isLoading`, `error` | Task 3 |
| 400ms debounce | Task 3 — `setTimeout(400)` |
| `SimulationControls` with slider 12-120, marks, label in years/months | Task 4 |
| Contribution input with R$ prefix | Task 4 |
| 5 rate inputs with class colors | Task 4 |
| "Restaurar defaults" button | Task 4 |
| `SimulationChart` with stacked areas + total line | Task 5 |
| Colors match INSTRUMENT_TYPE_COLORS | Task 2 + Task 5 |
| Abbreviated Y-axis (k/M) | Task 5 — `formatBRLAbbrev` |
| Custom tooltip with all classes + total | Task 5 — `CustomTooltip` |
| Skeleton while loading | Task 5 + Task 6 |
| 4 KPI cards: final, contributed, gain, CAGR | Task 6 |
| CAGR formula: `(final/initial)^(12/months) - 1` | Task 6 |
| Gain green/red | Task 6 |
| `/simulacion` page with two-column layout | Task 7 |
| Sidebar entry with TrendingUp/LineChart icon | Task 7 |
| Mobile: single column | Task 7 — `flex-col md:flex-row` |
| CONTEXT.md + PLAN.md + spec move | Task 8 |
