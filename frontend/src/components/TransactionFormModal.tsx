import { useEffect, useRef, useState } from 'react';
import { createTransaction, updateTransaction } from '../api/transactions';
import Modal from './ui/Modal';
import InstrumentCombobox from './ui/InstrumentCombobox';
import client from '../api/client';

const TYPE_OPTIONS = [
  { value: 'aplicacion', label: 'Aplicación' },
  { value: 'rescate', label: 'Rescate' },
  { value: 'provento', label: 'Provento' },
  { value: 'outro', label: 'Otro' },
];

const EMPTY_FORM = { date: '', type: 'aplicacion', amount_brl: '', amount_usd: '', notes: '' };

const roundTo = (v: number, dec: number) => Math.round(v * 10 ** dec) / 10 ** dec;

export interface InstrumentRef {
  id: number;
  name: string;
  custodian: string;
  currency?: 'BRL' | 'USD' | null;
}

export interface EditableTransaction {
  id: number;
  instrument_id: number;
  instrument_name: string;
  instrument_custodian: string;
  date: string;
  type: string;
  amount_brl?: number | null;
  amount_usd?: number | null;
  notes?: string | null;
}

export interface FixedInstrument {
  id: number;
  name: string;
  custodian: string;
  currency: 'BRL' | 'USD';
}

interface Props {
  open: boolean;
  onClose: () => void;
  onSaved: () => void;
  /** Lista para el combobox y para resolver la moneda del instrumento elegido. */
  instruments?: InstrumentRef[];
  /** Transacción a editar (el instrumento queda fijo). */
  editingTx?: EditableTransaction | null;
  /** Alta con el instrumento ya elegido y no editable. */
  fixedInstrument?: FixedInstrument | null;
}

export default function TransactionFormModal({ open, onClose, onSaved, instruments = [], editingTx = null, fixedInstrument = null }: Props) {
  const [form, setForm] = useState(EMPTY_FORM);
  const [formInstrumentId, setFormInstrumentId] = useState<number | ''>('');
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState('');

  // Quote lookup state
  const [quoteRate, setQuoteRate] = useState<number | null>(null);
  const [quoteFound, setQuoteFound] = useState<boolean | null>(null);
  const [manualRate, setManualRate] = useState('');
  const [overrideSecondary, setOverrideSecondary] = useState(false);

  const debounceRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const lockedInstrument = editingTx
    ? { name: editingTx.instrument_name, custodian: editingTx.instrument_custodian }
    : fixedInstrument;

  const resetQuoteState = () => {
    setQuoteRate(null);
    setQuoteFound(null);
    setManualRate('');
    setOverrideSecondary(false);
  };

  // Cada vez que se abre, el formulario arranca limpio (o con la transacción a editar)
  useEffect(() => {
    if (!open) return;
    resetQuoteState();
    setSaveError('');
    if (editingTx) {
      setForm({
        date: editingTx.date,
        type: editingTx.type,
        amount_brl: String(editingTx.amount_brl ?? ''),
        amount_usd: editingTx.amount_usd ? String(editingTx.amount_usd) : '',
        notes: editingTx.notes ?? '',
      });
      setFormInstrumentId(editingTx.instrument_id);
      setOverrideSecondary(true); // edit mode: both values already set intentionally
    } else {
      setForm(EMPTY_FORM);
      setFormInstrumentId(fixedInstrument?.id ?? '');
    }
  }, [open, editingTx, fixedInstrument]);

  const closeModal = () => {
    onClose();
  };

  // Derived values
  const selectedInstrument = fixedInstrument && fixedInstrument.id === formInstrumentId
    ? fixedInstrument
    : instruments.find(i => i.id === formInstrumentId);
  const instrumentCurrency: 'BRL' | 'USD' | null = selectedInstrument?.currency ?? null;
  const isFlow = form.type === 'aplicacion' || form.type === 'rescate';
  const showCurrencyUI = isFlow && instrumentCurrency !== null;

  const effectiveRate = quoteRate ?? (manualRate ? parseFloat(manualRate) : null);

  let calculatedSecondary: number | null = null;
  if (showCurrencyUI && effectiveRate) {
    if (instrumentCurrency === 'USD' && form.amount_usd) {
      const v = parseFloat(form.amount_usd);
      if (!isNaN(v) && v > 0) calculatedSecondary = roundTo(v * effectiveRate, 2);
    } else if (instrumentCurrency === 'BRL' && form.amount_brl) {
      const v = parseFloat(form.amount_brl);
      if (!isNaN(v) && v > 0) calculatedSecondary = roundTo(v / effectiveRate, 2);
    }
  }

  const month = form.date ? form.date.substring(0, 7) : '';

  // Fetch quote when date/instrument/type changes (debounced 300ms)
  useEffect(() => {
    if (!open || !isFlow || !form.date || formInstrumentId === '') {
      setQuoteRate(null);
      setQuoteFound(null);
      return;
    }
    if (debounceRef.current) clearTimeout(debounceRef.current);
    debounceRef.current = setTimeout(async () => {
      try {
        const res = await client.get('/api/quotes/lookup', { params: { month: form.date.substring(0, 7) } });
        setQuoteRate(res.data.rate);
        setQuoteFound(res.data.found);
        setManualRate('');
      } catch {
        setQuoteRate(null);
        setQuoteFound(null);
      }
    }, 300);
    return () => { if (debounceRef.current) clearTimeout(debounceRef.current); };
  }, [open, form.date, formInstrumentId, form.type]);

  const handleSave = async () => {
    setSaveError('');
    if (!form.date) { setSaveError('Ingresá una fecha.'); return; }
    if (!editingTx && formInstrumentId === '') { setSaveError('Seleccioná un instrumento.'); return; }

    // Validate primary field
    if (showCurrencyUI && instrumentCurrency === 'USD') {
      if (!form.amount_usd) { setSaveError('Ingresá el monto en USD.'); return; }
    } else {
      if (!form.amount_brl) { setSaveError('Ingresá el monto en BRL.'); return; }
    }

    setSaving(true);
    try {
      let amount_brl: number | undefined;
      let amount_usd: number | undefined;

      if (showCurrencyUI && instrumentCurrency === 'USD') {
        amount_usd = parseFloat(form.amount_usd) || undefined;
        amount_brl = overrideSecondary
          ? (parseFloat(form.amount_brl) || undefined)
          : (calculatedSecondary ?? undefined);
      } else if (showCurrencyUI && instrumentCurrency === 'BRL') {
        amount_brl = parseFloat(form.amount_brl) || undefined;
        amount_usd = overrideSecondary
          ? (parseFloat(form.amount_usd) || undefined)
          : (calculatedSecondary ?? undefined);
      } else {
        // provento/outro or no currency: free fields
        amount_brl = form.amount_brl ? Number(form.amount_brl) : undefined;
        amount_usd = form.amount_usd ? Number(form.amount_usd) : undefined;
      }

      const payload = {
        date: form.date,
        type: form.type,
        amount_brl,
        amount_usd,
        notes: form.notes || undefined,
      };

      if (editingTx) {
        await updateTransaction(editingTx.id, payload);
      } else {
        await createTransaction({ ...payload, instrument_id: Number(formInstrumentId) });
      }
      closeModal();
      onSaved();
    } catch (err: any) {
      const detail = err?.response?.data?.detail;
      setSaveError(typeof detail === 'string' ? detail : 'No se pudo guardar la transacción.');
    } finally {
      setSaving(false);
    }
  };

  const showOverrideCheckbox = showCurrencyUI && form.date && formInstrumentId !== '' &&
    (quoteFound === true || (quoteFound === false && manualRate !== ''));

  return (
        <Modal open={open} onClose={closeModal} title={editingTx ? 'Editar Transacción' : 'Nueva Transacción'} size="md">
          <div className="space-y-4">
            <div>
              <label className="block text-sm font-medium mb-1">Instrumento *</label>
              {lockedInstrument ? (
                <div className="input bg-gray-50 dark:bg-gray-800 text-gray-600 dark:text-gray-400 cursor-not-allowed">
                  {lockedInstrument.name}
                  <span className="ml-2 text-xs text-gray-400">({lockedInstrument.custodian})</span>
                </div>
              ) : (
                <InstrumentCombobox
                  value={formInstrumentId}
                  onChange={setFormInstrumentId}
                  instruments={instruments}
                />
              )}
            </div>
  
            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="block text-sm font-medium mb-1">Fecha *</label>
                <input type="date" className="input" value={form.date} onChange={e => setForm(f => ({ ...f, date: e.target.value }))} />
              </div>
              <div>
                <label className="block text-sm font-medium mb-1">Tipo *</label>
                <select className="input" value={form.type} onChange={e => setForm(f => ({ ...f, type: e.target.value }))}>
                  {TYPE_OPTIONS.map(o => <option key={o.value} value={o.value}>{o.label}</option>)}
                </select>
              </div>
            </div>
  
            {/* Amount fields */}
            {showCurrencyUI ? (
              <>
                <div className="grid grid-cols-2 gap-3">
                  {instrumentCurrency === 'BRL' ? (
                    <>
                      <div>
                        <label className="block text-sm font-medium mb-1">Monto BRL *</label>
                        <input
                          type="number"
                          className="input"
                          placeholder="0.00"
                          value={form.amount_brl}
                          onChange={e => setForm(f => ({ ...f, amount_brl: e.target.value }))}
                        />
                      </div>
                      <div>
                        <label className="flex items-center gap-1.5 text-sm font-medium mb-1">
                          Monto USD
                          <span className={`text-xs px-1.5 py-0.5 rounded font-normal ${overrideSecondary ? 'bg-amber-100 text-amber-700 dark:bg-amber-900/30 dark:text-amber-400' : 'bg-gray-100 text-gray-500 dark:bg-gray-700 dark:text-gray-400'}`}>
                            {overrideSecondary ? 'manual' : 'calculado'}
                          </span>
                        </label>
                        <input
                          type="number"
                          className={`input ${!overrideSecondary ? 'bg-gray-50 dark:bg-gray-800 text-gray-400' : ''}`}
                          placeholder={!effectiveRate ? 'Sin cotización' : '0.00'}
                          disabled={!overrideSecondary}
                          value={overrideSecondary ? form.amount_usd : (calculatedSecondary !== null ? String(calculatedSecondary) : '')}
                          onChange={e => setForm(f => ({ ...f, amount_usd: e.target.value }))}
                        />
                      </div>
                    </>
                  ) : (
                    <>
                      <div>
                        <label className="block text-sm font-medium mb-1">Monto USD *</label>
                        <input
                          type="number"
                          className="input"
                          placeholder="0.00"
                          value={form.amount_usd}
                          onChange={e => setForm(f => ({ ...f, amount_usd: e.target.value }))}
                        />
                      </div>
                      <div>
                        <label className="flex items-center gap-1.5 text-sm font-medium mb-1">
                          Monto BRL
                          <span className={`text-xs px-1.5 py-0.5 rounded font-normal ${overrideSecondary ? 'bg-amber-100 text-amber-700 dark:bg-amber-900/30 dark:text-amber-400' : 'bg-gray-100 text-gray-500 dark:bg-gray-700 dark:text-gray-400'}`}>
                            {overrideSecondary ? 'manual' : 'calculado'}
                          </span>
                        </label>
                        <input
                          type="number"
                          className={`input ${!overrideSecondary ? 'bg-gray-50 dark:bg-gray-800 text-gray-400' : ''}`}
                          placeholder={!effectiveRate ? 'Sin cotización' : '0.00'}
                          disabled={!overrideSecondary}
                          value={overrideSecondary ? form.amount_brl : (calculatedSecondary !== null ? String(calculatedSecondary) : '')}
                          onChange={e => setForm(f => ({ ...f, amount_brl: e.target.value }))}
                        />
                      </div>
                    </>
                  )}
                </div>
  
                {/* Quote info block */}
                {form.date && formInstrumentId !== '' && (
                  <div className="space-y-2">
                    {quoteFound === true && (
                      <p className="text-xs text-gray-400">
                        Cotización del mes: R$ {quoteRate!.toFixed(4)}
                      </p>
                    )}
                    {quoteFound === false && (
                      <>
                        <div className="text-xs bg-amber-50 dark:bg-amber-900/20 text-amber-700 dark:text-amber-400 border border-amber-200 dark:border-amber-800 rounded px-3 py-2">
                          ⚠️ No hay cotización registrada para {month}.
                        </div>
                        <div>
                          <label className="block text-xs font-medium mb-1 text-gray-600 dark:text-gray-400">
                            Cotización USD/BRL (solo para este cálculo)
                          </label>
                          <input
                            type="number"
                            step="0.0001"
                            className="input text-sm"
                            placeholder="5.2000"
                            value={manualRate}
                            onChange={e => setManualRate(e.target.value)}
                          />
                          <p className="text-xs text-gray-400 mt-1">Este valor no se guarda. Solo se usa para calcular el segundo monto.</p>
                        </div>
                      </>
                    )}
                  </div>
                )}
  
                {/* Override checkbox */}
                {showOverrideCheckbox && (
                  <label className="flex items-center gap-2 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={overrideSecondary}
                      className="rounded"
                      onChange={e => {
                        setOverrideSecondary(e.target.checked);
                        if (e.target.checked && calculatedSecondary !== null) {
                          if (instrumentCurrency === 'USD') {
                            setForm(f => ({ ...f, amount_brl: String(calculatedSecondary) }));
                          } else {
                            setForm(f => ({ ...f, amount_usd: String(calculatedSecondary) }));
                          }
                        }
                      }}
                    />
                    <span className="text-sm text-gray-600 dark:text-gray-400">
                      Editar monto {instrumentCurrency === 'USD' ? 'BRL' : 'USD'} manualmente
                    </span>
                  </label>
                )}
              </>
            ) : (
              /* provento / outro / no instrument selected */
              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="block text-sm font-medium mb-1">Monto BRL *</label>
                  <input type="number" className="input" placeholder="0.00" value={form.amount_brl} onChange={e => setForm(f => ({ ...f, amount_brl: e.target.value }))} />
                </div>
                <div>
                  <label className="block text-sm font-medium mb-1">Monto USD (opcional)</label>
                  <input type="number" className="input" placeholder="0.00" value={form.amount_usd} onChange={e => setForm(f => ({ ...f, amount_usd: e.target.value }))} />
                </div>
              </div>
            )}
  
            <div>
              <label className="block text-sm font-medium mb-1">Notas</label>
              <textarea className="input resize-none" rows={2} value={form.notes} onChange={e => setForm(f => ({ ...f, notes: e.target.value }))} />
            </div>
            {saveError && <p className="text-sm text-red-500">{saveError}</p>}
            <div className="flex gap-3 pt-2">
              <button className="btn-secondary flex-1" onClick={closeModal}>Cancelar</button>
              <button className="btn-primary flex-1" onClick={handleSave} disabled={saving}>
                {saving ? 'Guardando...' : 'Guardar'}
              </button>
            </div>
          </div>
        </Modal>
  );
}
