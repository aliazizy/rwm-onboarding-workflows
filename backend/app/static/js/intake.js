const _intakeDataset = (typeof document !== 'undefined' && document.body && document.body.dataset) ? document.body.dataset : {};
const _intakeBoot = (typeof __brades_intake !== 'undefined' && __brades_intake) ? __brades_intake : {};
let currentRevision = Number(_intakeDataset.revision ?? _intakeBoot.revision ?? 1);
const caseId = _intakeDataset.caseId ?? _intakeBoot.caseId ?? "";
const csrfToken = _intakeDataset.csrfToken ?? _intakeBoot.csrfToken ?? "";

async function saveDraft() {
  const fields = document.querySelectorAll('.intake-field');
  const responses = [];
  fields.forEach(el => {
    const step = el.getAttribute('data-step');
    const field = el.getAttribute('data-field');
    let val;
    if (el.type === 'checkbox') {
      val = el.checked;
    } else if (el.type === 'number') {
      val = el.value === '' ? null : Number(el.value);
    } else {
      val = el.value === '' ? null : el.value;
    }
    responses.push({ step_key: step, field_key: field, field_value: val });
  });

  const btn = document.getElementById('save-draft-btn');
  btn.disabled = true;
  btn.innerText = 'Saving...';

  try {
    const res = await fetch(`/api/cases/${caseId}/intake`, {
      method: 'PUT',
      headers: {
        'Content-Type': 'application/json',
        'X-CSRF-Token': csrfToken,
      },
      body: JSON.stringify({
        expected_revision: currentRevision,
        responses: responses,
      })
    });

    if (res.status === 409) {
      document.getElementById('conflict-banner').style.display = 'block';
      btn.innerText = 'Save Conflict';
      return;
    }

    if (!res.ok) {
      const err = await res.json();
      alert('Error saving draft: ' + (err.detail?.message || err.detail || 'Unknown error'));
      btn.disabled = false;
      btn.innerText = 'Save Draft';
      return;
    }

    const data = await res.json();
    currentRevision = data.revision;
    if (document.body && document.body.dataset) {
      document.body.dataset.revision = String(currentRevision);
    }
    document.getElementById('case-revision').innerText = currentRevision;
    btn.disabled = false;
    btn.innerText = 'Draft Saved ✓';
    setTimeout(() => { btn.innerText = 'Save Draft'; }, 2500);
  } catch (err) {
    alert('Network error while saving: ' + err);
    btn.disabled = false;
    btn.innerText = 'Save Draft';
  }
}
