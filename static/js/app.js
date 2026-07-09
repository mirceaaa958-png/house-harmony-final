// ── House Harmony — app.js ──
// Toate interactiunile JS care comunica cu Flask backend

// ── TASK GENERATION ──
// La incarcarea paginii, asiguram ca taskurile exista
async function ensureTasksExist() {
  try {
    await fetch('/tasks/generate', { method: 'POST' });
  } catch(e) {
    console.warn('Task generation skipped:', e);
  }
}

// ── GDPR EXPORT ──
function exportMyData() {
  window.location.href = '/gdpr/export';
}

// ── GDPR DELETE ──
function deleteMyAccount() {
  if(!confirm('Are you sure? All your data will be permanently deleted. This cannot be undone.')) return;
  fetch('/gdpr/delete', { method: 'POST' })
    .then(r => r.json())
    .then(data => {
      if(data.ok) window.location.href = '/login';
      else alert('Error: ' + data.error);
    });
}

// ── ADMIN: VALIDATE COMPLAINT ──
function validateComplaintAdmin(complaintId, targetId) {
  fetch('/admin/complaint/validate', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ complaint_id: complaintId, target_tenant_id: targetId })
  })
  .then(r => r.json())
  .then(data => {
    if(data.ok) { showToast('-5 XP applied'); location.reload(); }
    else showToast('Error: ' + data.error);
  });
}

// ── ADMIN: DISMISS COMPLAINT ──
function dismissComplaintAdmin(complaintId) {
  fetch('/admin/complaint/dismiss', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ complaint_id: complaintId })
  })
  .then(r => r.json())
  .then(data => {
    if(data.ok) { showToast('Complaint dismissed'); location.reload(); }
  });
}

// ── ADMIN: REMOVE TENANT ──
function removeTenantAdmin(tenantId, tenantName) {
  if(!confirm(`Remove ${tenantName}? All their data will be permanently deleted (GDPR Art. 17).`)) return;
  fetch(`/admin/tenant/${tenantId}`, { method: 'DELETE' })
    .then(r => r.json())
    .then(data => {
      if(data.ok) { showToast(tenantName + ' removed'); location.reload(); }
      else showToast('Error: ' + data.error);
    });
}

// ── ADMIN: SEND INVITE ──
function sendInviteAdmin(name, email) {
  return fetch('/admin/invite', {
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body: `name=${encodeURIComponent(name)}&email=${encodeURIComponent(email)}`
  })
  .then(r => r.json());
}

// ── ADMIN: APPLY PENALTIES ──
function applyPenalties() {
  fetch('/admin/apply-penalties', { method: 'POST' })
    .then(r => r.json())
    .then(data => {
      if(data.ok) showToast(`Penalties applied to ${data.penalized} tasks`);
    });
}

// ── UTILITY: showToast (fallback if base.html not loaded) ──
if(typeof showToast === 'undefined') {
  window.showToast = function(msg, duration=3000) {
    const existing = document.getElementById('toast');
    if(existing) {
      existing.textContent = msg;
      existing.classList.add('show');
      setTimeout(() => existing.classList.remove('show'), duration);
    } else { console.log('Toast:', msg); }
  };
}
