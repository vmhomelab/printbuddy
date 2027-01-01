import type { ReactNode } from 'react';
import { CircleCheck, CircleX, Loader2, Pause, Power, Printer, TriangleAlert } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { PlateClearedIcon } from './icons/PlateClearedIcon';
import type { PrinterPanelState } from '../utils/printerStatus';

const GREEN = 'bg-status-ok text-gray-950';
const YELLOW = 'bg-yellow-400 text-gray-950';
const ORANGE = 'bg-orange-500 text-gray-950';
const RED = 'bg-status-error text-gray-950';
const DARK = 'bg-bambu-dark-tertiary text-bambu-gray';

interface PanelAction {
  onClick: () => void;
  /** What the press does, or why it does nothing. */
  hint: string;
  disabled?: boolean;
  pending?: boolean;
}

interface PrinterPanelProps {
  state: PrinterPanelState;
  /** Icons only, for the small cards. */
  compact?: boolean;
  /** Left out when no smart plug is assigned: the key is then only a light. */
  power?: PanelAction;
  /** Used while the plate waits. */
  plate?: PanelAction;
}

function PanelKey({ name, value, label, text = label, color, icon, blink, compact, action }: {
  name: string;
  value: string | null;
  label: string;
  /** Shorter wording for the key itself; the icon says what it is about. */
  text?: string;
  color: string;
  icon: ReactNode;
  blink?: boolean;
  compact?: boolean;
  action?: PanelAction;
}) {
  const className = `flex min-w-0 items-center justify-center gap-1.5 px-1 ${compact ? 'h-7' : 'h-9'} text-[length:var(--pc-t12,12px)] font-semibold transition-colors ${color} ${blink ? 'printer-panel-blink' : ''}`;
  const content = (
    <>
      {action?.pending ? <Loader2 className="h-4 w-4 flex-shrink-0 animate-spin" /> : icon}
      {!compact && text && <span className="truncate">{text}</span>}
    </>
  );
  const shared = { 'data-panel': name, 'data-value': value ?? undefined };
  if (!action) {
    return <div {...shared} role="img" aria-label={label} title={label} className={className}>{content}</div>;
  }
  const hint = `${label}. ${action.hint}`;
  return (
    <button
      {...shared}
      type="button"
      onClick={action.onClick}
      disabled={action.disabled || action.pending}
      aria-label={hint}
      title={hint}
      className={`${className} enabled:hover:brightness-110 enabled:active:brightness-90 disabled:cursor-not-allowed`}
    >
      {content}
    </button>
  );
}

/** Three keys on top of a printer card: power, plate and print. */
export function PrinterPanel({ state, compact, power, plate }: PrinterPanelProps) {
  const { t } = useTranslation();
  const icon = 'h-4 w-4 flex-shrink-0';

  const powerLook = {
    on: { color: GREEN, label: t('printers.panel.on') },
    unseen: { color: GREEN, label: t('printers.panel.unseen'), text: t('printers.panel.on') },
    off: { color: RED, label: t('printers.panel.off') },
  };
  const plateLook = {
    free: { color: GREEN, label: t('printers.plateStatus.cleared'), text: t('printers.panel.plateFree') },
    waiting: { color: ORANGE, label: t('printers.plateStatus.notCleared'), text: t('printers.panel.plateWaiting') },
    inUse: { color: DARK, label: t('printers.plateStatus.inUse'), text: t('printers.panel.plateInUse') },
  };
  const printLook = {
    ready: { color: GREEN, label: t('printers.status.available'), icon: <CircleCheck className={icon} /> },
    finished: { color: GREEN, label: t('printers.status.finished'), icon: <CircleCheck className={icon} /> },
    cancelled: { color: GREEN, label: t('printers.panel.cancelled'), icon: <CircleX className={icon} /> },
    printing: { color: YELLOW, label: t('printers.status.printing'), icon: <Printer className={icon} /> },
    // Klipper and PrusaLink do not say why a print is paused: only a known error is red.
    paused: { color: YELLOW, label: t('printers.status.paused'), icon: <Pause className={icon} /> },
    fault: { color: RED, label: t('printers.status.error'), icon: <TriangleAlert className={icon} /> },
    failed: { color: RED, label: t('printers.status.error'), icon: <TriangleAlert className={icon} /> },
  };
  const none = { color: DARK, label: '' };
  const powerKey = state.power ? powerLook[state.power] : none;
  const plateKey = state.plate ? plateLook[state.plate] : none;
  const printKey = state.print ? printLook[state.print] : { ...none, icon: <Printer className={icon} /> };

  return (
    <div
      data-testid="printer-panel"
      className="grid flex-shrink-0 auto-cols-fr grid-flow-col gap-px overflow-hidden rounded-t-[11px]"
    >
      <PanelKey name="power" value={state.power} {...powerKey} icon={<Power className={icon} />} compact={compact} action={state.power ? power : undefined} />
      {/* No plate key when the plate check is off; while loading it keeps its place. */}
      {(state.plate || !state.power) && (
        <PanelKey name="plate" value={state.plate} {...plateKey} icon={<PlateClearedIcon className="h-4 w-5 flex-shrink-0" />} compact={compact} action={state.plate === 'waiting' ? plate : undefined} />
      )}
      <PanelKey name="print" value={state.print} {...printKey} blink={state.print === 'paused' || state.print === 'fault'} compact={compact} />
    </div>
  );
}
