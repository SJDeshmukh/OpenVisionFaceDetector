import { useEffect, useRef, useState } from 'react';
import { AlertTriangle, CheckCircle2, Info, ShieldAlert, X } from 'lucide-react';
import { settleDialog, showAlert, subscribeToDialogs } from '../lib/dialogService';

const toneStyles = {
  success: {
    icon: CheckCircle2,
    iconClass: 'bg-emerald-500/15 text-emerald-400 border-emerald-500/25',
    buttonClass: 'bg-emerald-600 hover:bg-emerald-500 focus:ring-emerald-500/30',
  },
  error: {
    icon: AlertTriangle,
    iconClass: 'bg-rose-500/15 text-rose-400 border-rose-500/25',
    buttonClass: 'bg-rose-600 hover:bg-rose-500 focus:ring-rose-500/30',
  },
  danger: {
    icon: ShieldAlert,
    iconClass: 'bg-red-500/15 text-red-400 border-red-500/25',
    buttonClass: 'bg-red-600 hover:bg-red-500 focus:ring-red-500/30',
  },
  info: {
    icon: Info,
    iconClass: 'bg-violet-500/15 text-violet-400 border-violet-500/25',
    buttonClass: 'bg-violet-600 hover:bg-violet-500 focus:ring-violet-500/30',
  },
};

const AppDialogHost = () => {
  const [dialog, setDialog] = useState(null);
  const [inputValue, setInputValue] = useState('');
  const primaryButtonRef = useRef(null);
  const inputRef = useRef(null);
  const dialogRef = useRef(null);

  useEffect(() => subscribeToDialogs(setDialog), []);

  useEffect(() => {
    if (!dialog) return;
    setInputValue(dialog.defaultValue || '');
    const focusTimer = window.setTimeout(() => {
      if (dialog.kind === 'prompt') inputRef.current?.focus();
      else primaryButtonRef.current?.focus();
    }, 40);
    return () => window.clearTimeout(focusTimer);
  }, [dialog]);

  useEffect(() => {
    const originalAlert = window.alert;
    window.alert = (message) => {
      void showAlert(message);
    };
    return () => {
      window.alert = originalAlert;
    };
  }, []);

  useEffect(() => {
    if (!dialog) return undefined;
    const handleKeyDown = (event) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        const canCancel = dialog.kind === 'confirm' || dialog.kind === 'prompt';
        settleDialog(canCancel ? (dialog.kind === 'prompt' ? null : false) : true);
        return;
      }
      if (event.key !== 'Tab' || !dialogRef.current) return;
      const focusable = Array.from(dialogRef.current.querySelectorAll(
        'button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
      ));
      if (focusable.length === 0) return;
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    };
    document.addEventListener('keydown', handleKeyDown);
    return () => document.removeEventListener('keydown', handleKeyDown);
  }, [dialog]);

  if (!dialog) return null;

  const style = toneStyles[dialog.tone] || toneStyles.info;
  const Icon = style.icon;
  const hasCancel = dialog.kind === 'confirm' || dialog.kind === 'prompt';
  const confirmDisabled = dialog.kind === 'prompt' && dialog.required && !inputValue.trim();

  const submit = () => {
    if (confirmDisabled) return;
    settleDialog(dialog.kind === 'prompt' ? inputValue.trim() : true);
  };

  const cancel = () => settleDialog(dialog.kind === 'prompt' ? null : false);

  return (
    <div
      className="fixed inset-0 z-[10000] flex items-center justify-center bg-black/65 p-3 backdrop-blur-sm sm:p-4"
      role="presentation"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget && hasCancel) cancel();
      }}
    >
      <section
        ref={dialogRef}
        role="alertdialog"
        aria-modal="true"
        aria-labelledby="app-dialog-title"
        aria-describedby="app-dialog-message"
        className="flex max-h-[calc(100dvh-1.5rem)] w-full max-w-md flex-col overflow-hidden rounded-2xl border border-[var(--border-card)] bg-[var(--bg-card)] text-[var(--text-primary)] shadow-[0_28px_90px_rgba(0,0,0,0.48)] animate-in fade-in zoom-in-95 duration-150 sm:max-h-[calc(100dvh-2rem)]"
      >
        <div className="flex min-h-0 items-start gap-3 overflow-y-auto p-4 sm:gap-4 sm:p-6">
          <div className={`flex h-11 w-11 shrink-0 items-center justify-center rounded-xl border ${style.iconClass}`}>
            <Icon size={21} aria-hidden="true" />
          </div>
          <div className="min-w-0 flex-1">
            <div className="flex items-start justify-between gap-3">
              <h2 id="app-dialog-title" className="text-lg font-bold leading-6">
                {dialog.title}
              </h2>
              {hasCancel && (
                <button
                  type="button"
                  onClick={cancel}
                  className="-mr-1 rounded-lg p-1.5 text-[var(--text-tertiary)] transition hover:bg-[var(--bg-card-alt)] hover:text-[var(--text-primary)] focus:outline-none focus:ring-2 focus:ring-violet-500/30"
                  aria-label="Close dialog"
                >
                  <X size={18} />
                </button>
              )}
            </div>
            <p id="app-dialog-message" className="mt-2 whitespace-pre-wrap text-sm leading-6 text-[var(--text-secondary)]">
              {dialog.message}
            </p>
            {dialog.kind === 'prompt' && (
              <input
                ref={inputRef}
                value={inputValue}
                onChange={(event) => setInputValue(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === 'Enter') {
                    event.preventDefault();
                    submit();
                  }
                }}
                placeholder={dialog.placeholder}
                className="mt-4 w-full rounded-xl border border-[var(--border-strong)] bg-[var(--bg-input)] px-3.5 py-2.5 text-sm text-[var(--text-primary)] outline-none transition placeholder:text-[var(--text-tertiary)] focus:border-violet-500 focus:ring-2 focus:ring-violet-500/20"
              />
            )}
          </div>
        </div>
        <div className="grid shrink-0 grid-cols-1 gap-2 border-t border-[var(--border-card)] bg-[var(--bg-card-alt)] px-4 py-3 sm:flex sm:items-center sm:justify-end sm:px-6 sm:py-4">
          {hasCancel && (
            <button
              type="button"
              onClick={cancel}
              className="order-2 w-full rounded-xl border border-[var(--border-strong)] px-4 py-2.5 text-sm font-semibold text-[var(--text-secondary)] transition hover:bg-[var(--bg-card)] hover:text-[var(--text-primary)] focus:outline-none focus:ring-2 focus:ring-violet-500/20 sm:order-1 sm:w-auto"
            >
              {dialog.cancelLabel}
            </button>
          )}
          <button
            ref={primaryButtonRef}
            type="button"
            onClick={submit}
            disabled={confirmDisabled}
            className={`order-1 w-full rounded-xl px-4 py-2.5 text-sm font-bold text-white shadow-lg transition focus:outline-none focus:ring-4 disabled:cursor-not-allowed disabled:opacity-50 sm:order-2 sm:w-auto ${style.buttonClass}`}
          >
            {dialog.confirmLabel}
          </button>
        </div>
      </section>
    </div>
  );
};

export default AppDialogHost;
