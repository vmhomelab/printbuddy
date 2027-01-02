/**
 * Form dialogs must not close on a backdrop click (#108): an accidental click
 * outside "Add printer" used to discard everything the user had typed.
 */

import { describe, it, expect, beforeEach } from 'vitest';
import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { render } from '../utils';
import { PrintersPage } from '../../pages/PrintersPage';
import { http, HttpResponse } from 'msw';
import { server } from '../mocks/server';

describe('Add printer dialog backdrop (#108)', () => {
  beforeEach(() => {
    server.use(
      http.get('/api/v1/printers/', () => HttpResponse.json([])),
      http.get('/api/v1/queue/', () => HttpResponse.json([])),
      http.get('/api/v1/discovery/info', () =>
        HttpResponse.json({ is_docker: false, ssdp_running: false, scan_running: false, subnets: [] }),
      ),
    );
  });

  it('keeps the dialog and the typed values when the backdrop is clicked', async () => {
    const user = userEvent.setup();
    render(<PrintersPage />);
    await user.click(await screen.findByText(/add printer/i));
    const name = await screen.findByPlaceholderText('My Printer');
    await user.type(name, 'Ender 3');

    const backdrop = name.closest('.fixed.inset-0') as HTMLElement;
    expect(backdrop).toBeTruthy();
    await user.click(backdrop);

    expect(screen.getByPlaceholderText('My Printer')).toHaveValue('Ender 3');
  }, 10000);

  it('still closes on Escape', async () => {
    const user = userEvent.setup();
    render(<PrintersPage />);
    await user.click(await screen.findByText(/add printer/i));
    await screen.findByPlaceholderText('My Printer');

    await user.keyboard('{Escape}');

    expect(screen.queryByPlaceholderText('My Printer')).not.toBeInTheDocument();
  }, 10000);
});
