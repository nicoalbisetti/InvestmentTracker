import { useCallback, useEffect, useState } from 'react';
import {
  applyMerchantGroups, ExpCategory, ExpEntity, getCategories, getEntities, getMerchantGroups, MerchantGroup, reapplyRules,
} from '../../api/expenses';
import Combobox from './Combobox';
import { fmtMoney, KIND_LABELS } from '../../utils/expenses';

interface Choice { kind: string; category_id: string; entity_id: string; selected: boolean }
const groupId = (g: MerchantGroup) => `${g.key}|${g.sign}`;

/** Clasificar un comercio una vez crea una regla y la aplica a todas sus filas pendientes. */
export default function MerchantGroups({ onChanged }: { onChanged: () => void }) {
  const [groups, setGroups] = useState<MerchantGroup[]>([]);
  const [cats, setCats] = useState<ExpCategory[]>([]);
  const [ents, setEnts] = useState<ExpEntity[]>([]);
  const [choice, setChoice] = useState<Record<string, Choice>>({});
  const [msg, setMsg] = useState('');
  const [busy, setBusy] = useState(false);

  const [filters, setFilters] = useState({ q: '', sign: '', country: '' });
  const [debounced, setDebounced] = useState('');
  useEffect(() => { const t = setTimeout(() => setDebounced(filters.q), 300); return () => clearTimeout(t); }, [filters.q]);

  const load = useCallback(() => {
    getMerchantGroups(100, { q: debounced, sign: filters.sign, country: filters.country }).then(setGroups).catch(() => setMsg('No se pudieron cargar los comercios'));
  }, [debounced, filters.sign, filters.country]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => { getCategories().then(setCats).catch(() => {}); getEntities().then(setEnts).catch(() => {}); }, []);
  const filtering = filters.q !== '' || filters.sign !== '' || filters.country !== '';

  const get = (g: MerchantGroup): Choice =>
    choice[groupId(g)] ?? { kind: g.sign === 'negative' ? 'expense' : 'income', category_id: '', entity_id: '', selected: false };
  const set = (g: MerchantGroup, patch: Partial<Choice>) =>
    setChoice(c => ({ ...c, [groupId(g)]: { ...get(g), ...patch } }));

  const catOptions = cats.map(x => ({ value: String(x.id), label: x.name }));
  const entOptions = ents.map(x => ({ value: String(x.id), label: x.name }));

  const chosen = groups.filter(g => get(g).selected && (get(g).category_id || get(g).kind !== 'expense'));

  const apply = async () => {
    setBusy(true); setMsg('');
    try {
      const res = await applyMerchantGroups(chosen.map(g => {
        const c = get(g);
        return { key: g.key, sign: g.sign, kind: c.kind, category_id: c.category_id ? Number(c.category_id) : undefined, entity_id: c.entity_id ? Number(c.entity_id) : undefined };
      }));
      setMsg(`${res.length} regla(s) creadas; reclasificaron ${res.reduce((s, r) => s + r.applied, 0)} movimiento(s).`);
      setChoice({}); load(); onChanged();
    } catch { setMsg('No se pudieron aplicar las reglas'); } finally { setBusy(false); }
  };

  const reapply = async () => {
    const r = await reapplyRules();
    setMsg(`Reglas reaplicadas: ${r.reclassified} movimiento(s) reclasificados.`); load(); onChanged();
  };

  return (
    <div className="space-y-2 mb-4">
      <div className="flex flex-wrap items-center gap-3">
        <p className="text-xs text-slate-500">Elegí tipo y categoría por comercio y marcalo: se crea una regla y se aplica a todas sus filas.</p>
        <button className="btn-primary text-xs py-1" disabled={busy || chosen.length === 0} onClick={apply}>Crear {chosen.length} regla(s)</button>
        <button className="btn-secondary text-xs py-1" onClick={reapply}>Reaplicar reglas a pendientes</button>
        {msg && <span className="text-xs text-emerald-600">{msg}</span>}
      </div>
      <div className="flex flex-wrap items-end gap-2">
        <div className="w-64"><input className="input text-xs py-1" placeholder="Filtrar por comercio o descripción…" value={filters.q}
          onChange={e => setFilters(f => ({ ...f, q: e.target.value }))} /></div>
        <div className="w-44"><select className="input text-xs py-1" value={filters.sign} onChange={e => setFilters(f => ({ ...f, sign: e.target.value }))}>
          <option value="">Entradas y salidas</option><option value="negative">Sólo salidas (−)</option><option value="positive">Sólo entradas (＋)</option></select></div>
        <div className="w-40"><select className="input text-xs py-1" value={filters.country} onChange={e => setFilters(f => ({ ...f, country: e.target.value }))}>
          <option value="">Todos los países</option><option value="AR">Argentina</option><option value="BR">Brasil</option></select></div>
        {filtering && <button className="btn-secondary text-xs py-1" onClick={() => setFilters({ q: '', sign: '', country: '' })}>Limpiar</button>}
        <span className="text-xs text-slate-400">
          {groups.length} comercio(s){groups.length >= 100 ? ' (se muestran los 100 de mayor monto: afiná el filtro)' : ''}
        </span>
      </div>
      {groups.length === 0 ? <p className="text-sm text-slate-400">{filtering ? 'Ningún comercio coincide con el filtro.' : 'No quedan comercios sin clasificar.'}</p> : (
        <div className="max-h-96 overflow-auto border border-slate-100 dark:border-slate-800 rounded-lg">
          <table className="w-full text-xs">
            <thead className="bg-gray-50 dark:bg-gray-800 sticky top-0">
              <tr>{['', 'Comercio', 'Filas', 'Monto', 'Tipo', 'Categoría', 'Entidad'].map(h => <th key={h} className="px-2 py-2 text-left font-semibold text-gray-500 uppercase">{h}</th>)}</tr>
            </thead>
            <tbody className="divide-y divide-gray-100 dark:divide-gray-800">
              {groups.map(g => {
                const c = get(g);
                return (
                  <tr key={groupId(g)} className={c.selected ? 'bg-indigo-50/60 dark:bg-indigo-900/10' : ''}>
                    <td className="px-2 py-1"><input type="checkbox" checked={c.selected} onChange={e => set(g, { selected: e.target.checked })} /></td>
                    <td className="px-2 py-1 max-w-[260px]" title={g.sample.join(' · ')}>
                      <span className="truncate block">{g.sign === 'positive' ? '＋ ' : ''}{g.merchant}</span>
                      <span className="text-[10px] text-gray-400">{g.countries.join('/')} · {g.first.slice(0, 7)}→{g.last.slice(0, 7)}</span>
                    </td>
                    <td className="px-2 py-1 text-right">{g.count}</td>
                    <td className="px-2 py-1 font-mono text-right whitespace-nowrap" title={`≈ ${fmtMoney(g.total_brl)} (equivalente en BRL)`}>
                      {Object.entries(g.totals).map(([cur, v]) => <div key={cur}>{fmtMoney(v, cur, cur === 'USD' || cur === 'EUR' ? 2 : 0)}</div>)}
                    </td>
                    <td className="px-2 py-1"><select className="input text-xs py-0.5" value={c.kind} onChange={e => set(g, { kind: e.target.value, selected: true })}>
                      {Object.entries(KIND_LABELS).map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select></td>
                    <td className="px-2 py-1"><Combobox options={catOptions} value={c.category_id} placeholder="—" className="min-w-[160px]"
                      onChange={v => set(g, { category_id: v, selected: !!v })} /></td>
                    <td className="px-2 py-1"><Combobox options={entOptions} value={c.entity_id} placeholder="—" className="min-w-[110px]"
                      onChange={v => set(g, { entity_id: v })} /></td>
                  </tr>);
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
