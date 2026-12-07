const b = document.body;
const msg = document.querySelector('#message');

async function send(path, payload, button) {
  button.disabled = true;
  msg.textContent = 'Saving…';
  try {
    const r = await fetch(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': b.dataset.csrf },
      body: JSON.stringify(payload),
    });
    const data = await r.json();
    if (r.ok) {
      location.reload();
      return;
    }
    msg.textContent = r.status === 409
      ? 'This case changed. Reload and try again.'
      : (data.detail?.message || JSON.stringify(data.detail) || 'Could not save.');
    msg.scrollIntoView();
  } catch (e) {
    msg.textContent = 'Could not save. Check your connection.';
  } finally {
    button.disabled = false;
  }
}

const prefix = '/api/cases/' + encodeURIComponent(b.dataset.case);
document.querySelector('#submit').addEventListener('click', e =>
  send(prefix + '/submit', { expected_revision: Number(b.dataset.revision) }, e.target)
);

const participant = document.querySelector('#participant');
if (participant) {
  participant.addEventListener('submit', e => {
    e.preventDefault();
    const data = Object.fromEntries(new FormData(participant));
    data.expected_revision = Number(b.dataset.revision);
    send(prefix + '/participants', data, participant.querySelector('button'));
  });
}

document.querySelectorAll('.acknowledgement').forEach(f =>
  f.addEventListener('submit', e => {
    e.preventDefault();
    send(
      prefix + '/participants/' + encodeURIComponent(f.dataset.person) + '/acknowledgements/' + encodeURIComponent(f.dataset.document),
      {
        expected_revision: Number(b.dataset.revision),
        typed_name: f.querySelector('[name=typed_name]').value,
        acknowledged: f.querySelector('[name=acknowledged]').checked,
      },
      f.querySelector('button')
    );
  })
);

document.querySelectorAll('.invite').forEach(button =>
  button.addEventListener('click', () =>
    send(prefix + '/invitations', { recipient_email: button.dataset.email }, button)
  )
);
