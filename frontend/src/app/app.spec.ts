import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { Component, signal } from '@angular/core';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { Router, provideRouter } from '@angular/router';

import { App } from './app';
import { AuthService } from './core/auth.service';

@Component({ template: '<p>page</p>' })
class Page {}

describe('App frame', () => {
  let fixture: ComponentFixture<App>;
  let auth: AuthService;
  const loggedInState = signal(false);

  const root = () => fixture.nativeElement as HTMLElement;
  const el = (testId: string) => root().querySelector<HTMLElement>(`[data-testid="${testId}"]`);

  async function open(loggedIn: boolean) {
    TestBed.configureTestingModule({
      providers: [
        provideHttpClient(),
        provideHttpClientTesting(),
        provideRouter([
          { path: 'accounts', component: Page },
          { path: 'payments', component: Page },
          { path: 'login', component: Page },
        ]),
      ],
    });
    auth = TestBed.inject(AuthService);
    loggedInState.set(loggedIn);
    vi.spyOn(auth, 'isLoggedIn').mockImplementation(() => loggedInState());
    auth.user.set(
      loggedIn
        ? {
            id: 1,
            email: 'priya@example.com',
            full_name: 'Priya Vinayak Deshpande',
            date_joined: '2026-01-01T00:00:00Z',
          }
        : null,
    );
    fixture = TestBed.createComponent(App);
    await fixture.whenStable();
  }

  afterEach(() => TestBed.inject(HttpTestingController).verify());

  it('shows the main navigation, the customer and Log out when logged in', async () => {
    await open(true);
    const nav = root().querySelector('nav[aria-label="Main"]')!;
    expect([...nav.querySelectorAll('a')].map((a) => a.dataset['testid'])).toEqual([
      'nav-accounts',
      'nav-payments',
      'nav-transfer',
      'nav-beneficiaries',
      'nav-limits',
    ]);
    expect(el('user-name')!.textContent!.trim()).toBe('Priya Vinayak Deshpande');
    expect(el('logout')).not.toBeNull();
    expect(el('skip-link')!.getAttribute('href')).toBe('#content');
  });

  it('the skip link moves focus to the page without leaving it', async () => {
    await open(true);
    await TestBed.inject(Router).navigateByUrl('/payments');
    await fixture.whenStable();
    document.body.appendChild(root()); // focus needs the element in the document
    const click = new MouseEvent('click', { bubbles: true, cancelable: true });
    el('skip-link')!.dispatchEvent(click);
    expect(click.defaultPrevented).toBe(true); // no load of /#content, which would lose a half-filled form
    expect(document.activeElement?.id).toBe('content');
    expect(TestBed.inject(Router).url).toBe('/payments');
    root().remove();
  });

  it('keeps the page when logging in or out, so it is not built again', async () => {
    await open(true);
    await TestBed.inject(Router).navigateByUrl('/accounts');
    await fixture.whenStable();
    const page = root().querySelector('p');
    expect(page?.textContent).toBe('page');
    loggedInState.set(false);
    await fixture.whenStable();
    expect(root().querySelector('nav')).toBeNull();
    expect(root().querySelector('p')).toBe(page);
  });

  it('shows only the name of the bank when logged out', async () => {
    await open(false);
    expect(el('brand')).not.toBeNull();
    expect(root().querySelector('nav')).toBeNull();
    expect(el('menu-button')).toBeNull();
  });

  it('opens and closes the menu on small screens, saying so to screen readers', async () => {
    await open(true);
    const button = el('menu-button')!;
    expect(button.getAttribute('aria-expanded')).toBe('false');
    expect(button.getAttribute('aria-controls')).toBe('main-menu');
    expect(button.getAttribute('aria-label')).toBe('Menu');
    button.click();
    await fixture.whenStable();
    expect(button.getAttribute('aria-expanded')).toBe('true');
    expect(root().querySelector('#main-menu')!.classList).toContain('open');
    button.click();
    await fixture.whenStable();
    expect(button.getAttribute('aria-expanded')).toBe('false');
  });

  it('closes the menu after moving to another page, and on Escape', async () => {
    await open(true);
    el('menu-button')!.click();
    await fixture.whenStable();
    await TestBed.inject(Router).navigateByUrl('/payments');
    await fixture.whenStable();
    expect(el('menu-button')!.getAttribute('aria-expanded')).toBe('false');

    el('menu-button')!.click();
    await fixture.whenStable();
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }));
    await fixture.whenStable();
    expect(el('menu-button')!.getAttribute('aria-expanded')).toBe('false');
  });

  it('Escape in the open menu puts focus back on the menu button', async () => {
    await open(true);
    document.body.appendChild(root()); // focus needs the element in the document
    el('menu-button')!.click();
    await fixture.whenStable();
    el('nav-payments')!.focus();
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }));
    await fixture.whenStable();
    expect(document.activeElement).toBe(el('menu-button'));
    root().remove();
  });
});
