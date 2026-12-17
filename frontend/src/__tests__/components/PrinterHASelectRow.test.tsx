import { fireEvent, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const permissions = { denied: new Set<string>() };
const mockUseAuth = {
  user: { id: 1, username: 'operator', permissions: [] as string[] },
  authEnabled: true,
  loading: false,
  isAdmin: false,
  login: vi.fn(),
  loginWithToken: vi.fn(),
  logout: vi.fn(),
  refreshAuth: vi.fn(),
  hasPermission: vi.fn((permission: string) => !permissions.denied.has(permission)),
  hasAnyPermission: vi.fn(() => true),
  canModify: vi.fn(() => true),
};

vi.mock('../../contexts/AuthContext', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../contexts/AuthContext')>();
  return { ...actual, useAuth: () => mockUseAuth };
});

vi.mock('../../api/client', async () => {
  const actual = await vi.importActual<typeof import('../../api/client')>('../../api/client');
  return {
    ...actual,
    api: {
      ...actual.api,
      getHASelectStates: vi.fn(),
      chooseHASelectOption: vi.fn(),
    },
  };
});

import { CameraHASelectControls, PrinterHASelectRow } from '../../components/PrinterHASelectRow';
import { api } from '../../api/client';
import type { PrinterHASelectState } from '../../api/client';
import { render } from '../utils';

const getStates = vi.mocked(api.getHASelectStates);
const chooseOption = vi.mocked(api.chooseHASelectOption);

function state(overrides: Partial<PrinterHASelectState> = {}): PrinterHASelectState {
  return {
    id: 1,
    name: 'Camera Lens',
    entity_id: 'select.office_h3c_live_view_camera',
    state: 'main',
    options: ['main', 'Birdseye'],
    reachable: true,
    show_on_printer_card: true,
    show_in_camera_view: true,
    last_changed: null,
    ...overrides,
  };
}

describe('PrinterHASelectRow', () => {
  beforeEach(() => {
    permissions.denied = new Set();
    getStates.mockReset();
    chooseOption.mockReset();
  });

  it('renders nothing when no selects are bound', async () => {
    getStates.mockResolvedValue([]);
    render(<PrinterHASelectRow printerId={4} />);
    await waitFor(() => expect(getStates).toHaveBeenCalledWith(4, 'card'));
    expect(screen.queryByText('Selects')).not.toBeInTheDocument();
  });

  it('renders options and calls chooseHASelectOption with exact casing', async () => {
    getStates.mockResolvedValue([state()]);
    chooseOption.mockResolvedValue(state({ state: 'Birdseye' }));

    render(<PrinterHASelectRow printerId={4} />);
    const dropdown = await screen.findByLabelText('Camera Lens');
    expect(dropdown).toHaveValue('main');
    expect(dropdown).not.toBeDisabled();

    const user = userEvent.setup();
    await user.selectOptions(dropdown, 'Birdseye');

    await waitFor(() => expect(chooseOption).toHaveBeenCalledWith(1, 'Birdseye'));
    expect(await screen.findByText('Camera Lens set to Birdseye')).toBeInTheDocument();
  });

  it('disables unreachable selects and shows Unavailable', async () => {
    getStates.mockResolvedValue([state({ reachable: false, state: null, options: [] })]);
    render(<PrinterHASelectRow printerId={4} />);
    const dropdown = await screen.findByLabelText('Camera Lens');
    expect(dropdown).toBeDisabled();
    expect(screen.getByRole('option', { name: 'Unavailable' })).toBeInTheDocument();
  });

  it('disables selects when smart_plugs:control is denied', async () => {
    permissions.denied.add('smart_plugs:control');
    getStates.mockResolvedValue([state()]);
    render(<PrinterHASelectRow printerId={4} />);
    const dropdown = await screen.findByLabelText('Camera Lens');
    expect(dropdown).toBeDisabled();
    expect(dropdown.closest('label')).toHaveAttribute(
      'title',
      'You do not have permission to change Home Assistant selects'
    );
  });

  it('allows selecting when state is unknown (null) but entity is reachable with options', async () => {
    getStates.mockResolvedValue([state({ state: null, reachable: true })]);
    chooseOption.mockResolvedValue(state({ state: 'main' }));

    render(<PrinterHASelectRow printerId={4} />);
    const dropdown = await screen.findByLabelText('Camera Lens');
    expect(dropdown).not.toBeDisabled();
    expect(screen.getByRole('option', { name: 'Select option...' })).toBeDisabled();

    const user = userEvent.setup();
    await user.selectOptions(dropdown, 'main');
    await waitFor(() => expect(chooseOption).toHaveBeenCalledWith(1, 'main'));
  });
});

describe('CameraHASelectControls', () => {
  beforeEach(() => {
    permissions.denied = new Set();
    getStates.mockReset();
    chooseOption.mockReset();
  });

  it('queries the camera surface and stops drag mousedown propagation', async () => {
    getStates.mockResolvedValue([state()]);
    const onParentMouseDown = vi.fn();

    render(
      <div onMouseDown={onParentMouseDown}>
        <CameraHASelectControls printerId={7} compact />
      </div>
    );

    const dropdown = await screen.findByLabelText('Camera Lens');
    expect(getStates).toHaveBeenCalledWith(7, 'camera');
    fireEvent.mouseDown(dropdown);
    expect(onParentMouseDown).not.toHaveBeenCalled();
  });
});
