function _hhUrlBase64ToUint8Array(base64String) {
  const padding = '='.repeat((4 - base64String.length % 4) % 4);
  const base64 = (base64String + padding).replace(/-/g, '+').replace(/_/g, '/');
  const rawData = window.atob(base64);
  return Uint8Array.from([...rawData].map(c => c.charCodeAt(0)));
}

async function hhEnablePushNotifications() {
  if (!('serviceWorker' in navigator) || !('PushManager' in window)) return false;

  const permission = await Notification.requestPermission();
  if (permission !== 'granted') return false;

  const reg = await navigator.serviceWorker.ready;
  let sub = await reg.pushManager.getSubscription();
  if (!sub) {
    const res = await fetch('/push/public-key');
    const { publicKey } = await res.json();
    if (!publicKey) return false;
    sub = await reg.pushManager.subscribe({
      userVisibleOnly: true,
      applicationServerKey: _hhUrlBase64ToUint8Array(publicKey),
    });
  }

  await fetch('/push/subscribe', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(sub.toJSON()),
  });
  localStorage.setItem('hh_push_enabled', 'true');
  return true;
}

document.addEventListener('DOMContentLoaded', () => {
  if (!('serviceWorker' in navigator)) return;

  navigator.serviceWorker.register('/static/js/sw.js').catch(() => {});

  if (!('Notification' in window) || !('PushManager' in window)) return;
  if (Notification.permission !== 'default') return;

  const banner = document.createElement('div');
  banner.id = 'hhPushBanner';
  banner.style.cssText = 'position:fixed;bottom:16px;left:50%;transform:translateX(-50%);z-index:600;background:var(--card-dark,#1C1C1E);color:#fff;padding:12px 16px;border-radius:16px;display:flex;align-items:center;gap:10px;box-shadow:0 8px 24px rgba(0,0,0,0.3);font-family:inherit;font-size:13px;max-width:90vw;';
  banner.innerHTML = `
    <span>Activează notificările pentru gunoi, curățenie, reguli și facturi.</span>
    <button id="hhPushEnableBtn" style="background:#30D158;color:#000;border:none;border-radius:10px;padding:8px 12px;font-weight:700;font-size:12px;cursor:pointer;white-space:nowrap;">Activează</button>
    <button id="hhPushDismissBtn" style="background:none;border:none;color:#8E8E93;font-size:18px;cursor:pointer;line-height:1;">&times;</button>
  `;
  document.body.appendChild(banner);

  document.getElementById('hhPushEnableBtn').onclick = async () => {
    const ok = await hhEnablePushNotifications();
    banner.remove();
    if (typeof showToast === 'function') showToast(ok ? 'Notificări activate ✅' : 'Nu s-au putut activa notificările');
  };
  document.getElementById('hhPushDismissBtn').onclick = () => banner.remove();
});
