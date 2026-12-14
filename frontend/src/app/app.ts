import { Component, ElementRef, OnInit, inject, signal, viewChild } from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { NavigationEnd, Router, RouterLink, RouterLinkActive, RouterOutlet } from '@angular/router';
import { filter } from 'rxjs';

import { AuthService } from './core/auth.service';

@Component({
  selector: 'lb-root',
  imports: [RouterOutlet, RouterLink, RouterLinkActive],
  templateUrl: './app.html',
  styleUrl: './app.css',
  host: { '(document:keydown.escape)': 'closeMenu()' },
})
export class App implements OnInit {
  protected readonly auth = inject(AuthService);
  private readonly router = inject(Router);

  /** The menu on screens narrower than 1024 px; the sidebar ignores it. */
  readonly menuOpen = signal(false);
  private readonly menuButton = viewChild<ElementRef<HTMLElement>>('menuButton');
  private readonly menu = viewChild<ElementRef<HTMLElement>>('menu');
  private readonly content = viewChild.required<ElementRef<HTMLElement>>('content');

  constructor() {
    this.router.events
      .pipe(
        filter((e) => e instanceof NavigationEnd),
        takeUntilDestroyed(),
      )
      .subscribe(() => this.menuOpen.set(false));
  }

  ngOnInit(): void {
    // After a page reload the tokens are still stored, but the profile isn't: fetch it once.
    if (this.auth.isLoggedIn() && !this.auth.user()) {
      this.auth.loadUser().subscribe({ error: () => undefined }); // a 401 is handled by the interceptor
    }
  }

  /** Escape: close the menu, and if focus was in it (now hidden), give it back to the menu button. */
  closeMenu(): void {
    if (this.menuOpen() && this.menu()?.nativeElement.contains(document.activeElement)) {
      this.menuButton()?.nativeElement.focus();
    }
    this.menuOpen.set(false);
  }

  skipToContent(event: Event): void {
    event.preventDefault();
    this.content().nativeElement.focus();
  }

  logout(): void {
    this.auth.logout();
    void this.router.navigate(['/login']);
  }
}
