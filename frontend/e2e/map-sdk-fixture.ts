import type { Page } from '@playwright/test'

export async function installMapFixture(page: Page) {
  await page.route('https://webapi.amap.com/**', route => route.fulfill({ contentType: 'application/javascript', body: `
    window.mapSnapshots = []; window.mapPaths = [];
    class FakeTripMap {
      add(items) {
        if (Array.isArray(items)) window.mapSnapshots.push(items.map(i => i.options.title));
        else window.mapPaths.push(items.options.path);
      }
      clearMap() { window.mapPaths = []; window.fitPaths = [] }
      clearInfoWindow() {}
      setFitView(items) { window.fittedWidth = window.innerWidth; window.fitPaths = items.filter(i => i.options.path).map(i => i.options.path) }
      destroy() {}
    }
    class Marker { constructor(options) { this.options = options; } on() {} }
    window.AMap = { Map: FakeTripMap, Marker, Polyline: class { constructor(o) { this.options = o } }, InfoWindow: class { open() {} } };
    window.___onAPILoaded();
  ` }))
}
