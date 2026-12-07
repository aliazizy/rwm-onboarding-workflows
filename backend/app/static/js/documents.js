const body = document.body;
const form = document.querySelector('#upload');
const message = document.querySelector('#message');
let predecessor = null;

document.querySelectorAll('.replace').forEach(b => b.addEventListener('click', () => {
  predecessor = b.dataset.id;
  document.querySelector('#category').value = b.dataset.category;
  document.querySelector('#replacement').textContent = 'Replacing the selected document. Its previous version will remain in history.';
  form.scrollIntoView();
}));

document.querySelector('#reset').addEventListener('click', () => {
  predecessor = null;
  document.querySelector('#replacement').textContent = '';
});

form.addEventListener('submit', async e => {
  e.preventDefault();
  const file = document.querySelector('#file').files[0];
  if (!file) return;
  if (file.size > 5242880) {
    message.textContent = 'Choose a file no larger than 5 MiB.';
    return;
  }
  const params = new URLSearchParams({
    expected_revision: body.dataset.revision,
    category: document.querySelector('#category').value,
    file_name: file.name,
  });
  if (predecessor) params.set('predecessor_id', predecessor);
  const submit = form.querySelector('[type=submit]');
  submit.disabled = true;
  message.textContent = 'Uploading…';
  try {
    const r = await fetch('/api/cases/' + encodeURIComponent(body.dataset.case) + '/documents?' + params, {
      method: 'POST',
      headers: { 'X-CSRF-Token': body.dataset.csrf, 'Content-Type': file.type },
      body: file,
    });
    if (r.ok) {
      location.reload();
      return;
    }
    const data = await r.json();
    message.textContent = r.status === 409
      ? 'This case changed. Reload before uploading.'
      : (data.detail?.message || data.detail || 'Upload failed.');
  } catch (err) {
    message.textContent = 'Upload failed. Check your connection and try again.';
  } finally {
    submit.disabled = false;
  }
});

document.querySelectorAll('.document-review').forEach(reviewForm => reviewForm.addEventListener('submit', async e => {
  e.preventDefault();
  const decision = reviewForm.querySelector('[name=decision]').value;
  const reason = reviewForm.querySelector('[name=reason]').value.trim();
  if (decision === 'ChangesRequested' && !reason) {
    message.textContent = 'Enter a reason so the client knows what to replace.';
    return;
  }
  const button = reviewForm.querySelector('button');
  button.disabled = true;
  message.textContent = 'Saving decision…';
  try {
    const response = await fetch(
      '/api/cases/' + encodeURIComponent(body.dataset.case) + '/documents/' + encodeURIComponent(reviewForm.dataset.document) + '/review',
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': body.dataset.csrf },
        body: JSON.stringify({ expected_revision: Number(body.dataset.revision), decision, reason }),
      }
    );
    if (response.ok) {
      location.reload();
      return;
    }
    const data = await response.json();
    message.textContent = response.status === 409
      ? 'This document or case changed. Reload before reviewing.'
      : (data.detail?.message || data.detail || 'Could not save decision.');
  } catch (error) {
    message.textContent = 'Could not save decision. Check your connection.';
  } finally {
    button.disabled = false;
  }
}));
