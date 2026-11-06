import { useEffect, useState } from 'react';
import Modal from '../ui/Modal';
import { apiErrorDetail, conflictSummary, getSimilarGroups, previewRule, SimilarGroup, unifyRules } from '../../api/expenses';

interface Props { open: boolean; onClose: () => void; onDone: () => void }

export default function RuleCleanupModal({ open, onClose, onDone }: Props) {
  const [groups, setGroups] = useState<SimilarGroup[]>([]);
  const [patterns, setPatterns] = useState<Record<string, string>>({});
  const [excluded, setExcluded] = useState<Set<number>>(new Set());
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [msg, setMsg] = useState('');
  const keyOf = (g: SimilarGroup) => g.rule_ids.join('-');

  useEffect(() => {
    if (!open) return;
    setLoading(true); setError(''); setMsg(''); setExcluded(new Set());
    getSimilarGroups()
      .then(gs => { setGroups(gs); setPatterns(Object.fromEntries(gs.map(g => [keyOf(g), g.proposed_pattern]))); })
      .catch(() => setError('No se pudieron buscar reglas similares'))
      .finally(() => setLoading(false));
  }, [open]);

  const toggle = (id: number) => setExcluded(prev => {
    const next = new Set(prev);
    if (next.has(id)) next.delete(id); else next.add(id);
    return next;
  });

  const unify = async (g: SimilarGroup) => {
    const picked = g.rules.filter(r => !excluded.has(r.id));
    if (picked.length < 2) { setError('Seleccioná al menos 2 reglas para unificar'); return; }
    const ids = picked.map(r => r.id);
    const pattern = patterns[keyOf(g)]?.trim() ?? '';
    if (!pattern) { setError('El patrón no puede estar vacío'); return; }
    try {
      // Conflictos del patrón tal como quedó (puede haberse editado respecto de la propuesta).
      const first = picked[0];
      const probe = await previewRule({
        pattern, field: first.field, amount_sign: first.amount_sign, set_kind: first.set_kind, account_id: first.account_id,
        set_category_id: first.set_category_id, set_entity_id: first.set_entity_id, set_merchant: first.set_merchant,
        set_needs_review: first.set_needs_review, set_counterparty_account_id: first.set_counterparty_account_id,
        set_exclude_from_audit: first.set_exclude_from_audit, priority: Math.min(...picked.map(r => r.priority)), replaces: ids,
      });
      const warn = conflictSummary(probe.conflicts);
      const list = picked.map(r => `  ${r.pattern}`).join('\n');
      if (!confirm(`Se borrarán ${picked.length} reglas y se creará una sola:\n${list}\n\n→ ${pattern}\n(coincide con ${probe.count} pendiente(s))${warn ? `\n\n${warn}` : ''}\n\n¿Continuar?`)) return;
      const r = await unifyRules({ rule_ids: ids, pattern });
      // Las excluidas quedan; el grupo se vuelve a buscar para reflejar el estado real.
      const fresh = await getSimilarGroups();
      setGroups(fresh); setExcluded(new Set());
      setPatterns(Object.fromEntries(fresh.map(x => [keyOf(x), x.proposed_pattern])));
      setMsg(`Unificadas: se borraron ${r.deleted.length} reglas, ${r.applied} movimiento(s) pendiente(s) reclasificados`);
      setError(''); onDone();
    } catch (e) {
      const d = apiErrorDetail(e).detail;
      setError(typeof d === 'string' ? d : 'No se pudo unificar');
    }
  };

  return (
    <Modal open={open} onClose={onClose} title="Reglas similares" size="xl">
      <div className="space-y-4 text-sm">
        {loading && <p className="text-slate-400">Buscando…</p>}
        {error && <p className="text-rose-600">{error}</p>}
        {msg && <p className="text-emerald-600">{msg}</p>}
        {!loading && !groups.length && <p className="text-slate-400">No hay reglas similares.</p>}
        {groups.map(g => (
          <div key={keyOf(g)} className="card p-3 space-y-2">
            <ul className="font-mono text-xs text-slate-500 space-y-1">
              {g.rules.map(r => (
                <li key={r.id}>
                  <label className="flex items-start gap-2 cursor-pointer">
                    <input type="checkbox" className="mt-0.5" checked={!excluded.has(r.id)} onChange={() => toggle(r.id)} />
                    <span className={excluded.has(r.id) ? 'line-through opacity-60' : ''}>#{r.id} {r.pattern}</span>
                  </label>
                </li>
              ))}
            </ul>
            <div className="flex flex-col gap-1">
              <label className="text-xs text-gray-500">Patrón unificado (editable) · prioridad {g.priority} · coincide con {g.matched.count} pendiente(s)</label>
              <input className="input font-mono text-xs" value={patterns[keyOf(g)] ?? ''}
                onChange={e => setPatterns(p => ({ ...p, [keyOf(g)]: e.target.value }))} />
            </div>
            {conflictSummary(g.conflicts) && <pre className="text-xs text-amber-600 whitespace-pre-wrap">{conflictSummary(g.conflicts)}</pre>}
            {(() => {
              const n = g.rules.filter(r => !excluded.has(r.id)).length;
              return <button className="btn-primary text-sm py-1.5 disabled:opacity-50" disabled={n < 2} onClick={() => unify(g)}>Unificar y borrar {n} reglas</button>;
            })()}
          </div>
        ))}
      </div>
    </Modal>
  );
}
