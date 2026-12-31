export type PrinterUiState = 'printing' | 'idle' | 'paused' | 'finished' | 'offline' | 'error';

export interface PrinterStatusLike {
  connected?: boolean | null;
  state?: string | null;
}

/**
 * Classify printer status using the same buckets as the main Printers page.
 * Only the firmware/app canonical RUNNING state is considered actively printing;
 * stale job metadata or legacy display strings such as PRINTING do not imply an
 * active print by themselves.
 */
export function classifyPrinterStatus(status: PrinterStatusLike | undefined, hasKnownHmsErrors = false): PrinterUiState {
  if (!status?.connected) return 'offline';
  if (hasKnownHmsErrors) return 'error';

  switch (status.state) {
    case 'RUNNING':
      return 'printing';
    case 'PAUSE':
      return 'paused';
    case 'FINISH':
    case 'FAILED':
      return 'finished';
    default:
      return 'idle';
  }
}

export interface PrinterPanelState {
  /** `unseen`: the plug is on but the printer does not answer. */
  power: 'on' | 'unseen' | 'off' | null;
  /** null when the plate check is switched off in the settings. */
  plate: 'free' | 'waiting' | 'inUse' | null;
  /**
   * `paused`: the reason is not known, it may be on purpose. `fault`: the printer
   * reports an error, but the print can go on. `failed`: it cannot.
   */
  print: 'ready' | 'printing' | 'paused' | 'fault' | 'finished' | 'cancelled' | 'failed' | null;
}

const PRINTING_STATES = new Set(['PREPARE', 'SLICING', 'RUNNING']);
/** The states the scheduler starts a print from (`_is_printer_idle`). */
const STARTABLE_STATES = new Set(['IDLE', 'FINISH', 'FAILED']);

/** What the three keys on top of a printer card say: power, plate, print. */
export function printerPanelState({
  status,
  plugState,
  hasSevereError,
  requirePlateClear,
  awaitingPlateClear,
  lastPrintStatus,
}: {
  status: PrinterStatusLike | undefined;
  plugState?: string | null;
  hasSevereError: boolean;
  requirePlateClear: boolean;
  awaitingPlateClear: boolean;
  lastPrintStatus?: string | null;
}): PrinterPanelState {
  // No status yet: the page is loading, which is not the same as off.
  if (!status) return { power: null, plate: null, print: null };

  // The plug knows first: the connection takes a while to notice a power cut.
  const power = plugState === 'OFF' ? 'off' : status.connected ? 'on' : plugState === 'ON' ? 'unseen' : 'off';
  const live = power === 'on';
  const paused = live && status.state === 'PAUSE';
  const printing = live && PRINTING_STATES.has(status.state ?? '');
  const plateWaits = requirePlateClear && awaitingPlateClear;

  // `free` has to mean that the queue is not waiting for the plate, nor for
  // something else the printer is busy with.
  const plate = !requirePlateClear
    ? null
    : paused || printing
      ? 'inUse'
      : plateWaits
        ? 'waiting'
        : live && !STARTABLE_STATES.has(status.state ?? '') ? 'inUse' : 'free';

  let print: PrinterPanelState['print'];
  if (paused || printing) {
    print = hasSevereError ? 'fault' : paused ? 'paused' : 'printing';
  } else if (live && hasSevereError) {
    print = 'failed';
  } else if (plateWaits || (live && !requirePlateClear && (status.state === 'FINISH' || status.state === 'FAILED'))) {
    // How the last print ended, until the plate is confirmed. This is kept by
    // Printbuddy, so it also holds for a printer that auto power off cut.
    print =
      lastPrintStatus === 'failed'
        ? 'failed'
        : lastPrintStatus === 'cancelled' || lastPrintStatus === 'stopped' || lastPrintStatus === 'aborted'
          ? 'cancelled'
          : 'finished';
  } else {
    print = live ? 'ready' : null;
  }
  return { power, plate, print };
}
