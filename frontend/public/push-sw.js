self.addEventListener('push', (event) => {
  let payload;
  try { payload = event.data && event.data.json(); } catch { return; }
  if (!payload || payload.paper_only !== true || typeof payload.title !== 'string' ||
      typeof payload.body !== 'string' || typeof payload.tag !== 'string') return;
  event.waitUntil(self.registration.showNotification(payload.title.slice(0, 80), {
    body: payload.body.slice(0, 180), tag: payload.tag.slice(0, 60),
    data: { url: '/' }, renotify: false,
  }));
});

self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  event.waitUntil(self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then((windows) => {
    const open = windows.find((window) => new URL(window.url).origin === self.location.origin);
    return open ? open.focus() : self.clients.openWindow('/');
  }));
});
