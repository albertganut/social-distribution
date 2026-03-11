/**
 * iOS 18 / Figma-style Image Picker
 * Drag-and-drop, preview thumbnails, consistent dark/light mode
 */
(function() {
  'use strict';

  const SIZES = {
    thumb: 80,
    thumbGap: 10,
  };

  function initImagePicker(container) {
    if (!container) return;

    const dropZone = container.querySelector('.ios-drop-zone');
    const fileInput = container.querySelector('.ios-image-input');
    const previewGrid = container.querySelector('.ios-preview-grid');
    const addBtn = container.querySelector('.ios-add-btn');
    const emptyState = container.querySelector('.ios-empty-state');
    const hasImagesState = container.querySelector('.ios-has-images-state');

    if (!fileInput || !dropZone) return;

    function updateUI() {
      const files = fileInput.files;
      const count = files.length;
      const isEmpty = count === 0;

      if (emptyState) emptyState.classList.toggle('is-hidden', !isEmpty);
      if (hasImagesState) hasImagesState.classList.toggle('is-hidden', isEmpty);
      if (previewGrid) previewGrid.classList.toggle('has-items', !isEmpty);
      if (dropZone) dropZone.classList.toggle('has-files', !isEmpty);
    }

    function renderPreviews() {
      if (!previewGrid) return;
      previewGrid.innerHTML = '';
      const files = fileInput.files;
      for (let i = 0; i < files.length; i++) {
        const f = files[i];
        if (!f.type.startsWith('image/')) continue;
        const thumb = document.createElement('div');
        thumb.className = 'ios-thumb';
        const img = document.createElement('img');
        img.src = URL.createObjectURL(f);
        img.alt = f.name;
        img.onload = () => URL.revokeObjectURL(img.src);
        const badge = document.createElement('span');
        badge.className = 'ios-thumb-badge';
        badge.textContent = i === 0 ? '1' : String(i + 1);
        const removeBtn = document.createElement('button');
        removeBtn.type = 'button';
        removeBtn.className = 'ios-thumb-remove';
        removeBtn.setAttribute('aria-label', 'Remove image');
        removeBtn.innerHTML = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M18 6L6 18M6 6l12 12"/></svg>';
        removeBtn.onclick = () => removeFile(i);
        thumb.appendChild(img);
        thumb.appendChild(badge);
        thumb.appendChild(removeBtn);
        previewGrid.appendChild(thumb);
      }
      updateUI();
    }

    function removeFile(index) {
      const dt = new DataTransfer();
      const files = fileInput.files;
      for (let i = 0; i < files.length; i++) {
        if (i !== index) dt.items.add(files[i]);
      }
      fileInput.files = dt.files;
      renderPreviews();
    }

    function handleFiles(files) {
      if (!files || files.length === 0) return;
      const dt = new DataTransfer();
      const existing = fileInput.files;
      for (let i = 0; i < existing.length; i++) dt.items.add(existing[i]);
      for (let i = 0; i < files.length; i++) {
        if (files[i].type.startsWith('image/')) dt.items.add(files[i]);
      }
      fileInput.files = dt.files;
      renderPreviews();
    }

    function clickInput() {
      fileInput.click();
    }

    dropZone.addEventListener('click', (e) => {
      if (!e.target.closest('.ios-thumb-remove')) clickInput();
    });
    dropZone.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault();
        if (!e.target.closest('.ios-thumb-remove')) clickInput();
      }
    });
    if (addBtn) addBtn.addEventListener('click', (e) => { e.preventDefault(); e.stopPropagation(); clickInput(); });

    dropZone.addEventListener('dragover', (e) => {
      e.preventDefault();
      dropZone.classList.add('is-dragover');
    });
    dropZone.addEventListener('dragleave', () => {
      dropZone.classList.remove('is-dragover');
    });
    dropZone.addEventListener('drop', (e) => {
      e.preventDefault();
      dropZone.classList.remove('is-dragover');
      handleFiles(e.dataTransfer.files);
    });

    fileInput.addEventListener('change', renderPreviews);

    // Initial render for edit form (existing files shown via server-rendered thumbs)
    const existingThumbs = container.querySelectorAll('.ios-thumb-existing');
    if (existingThumbs.length > 0) {
      if (emptyState) emptyState.classList.add('is-hidden');
      if (hasImagesState) hasImagesState.classList.remove('is-hidden');
      if (dropZone) dropZone.classList.add('has-files');
    } else {
      updateUI();
    }
  }

  document.addEventListener('DOMContentLoaded', function() {
    document.querySelectorAll('.ios-image-picker').forEach(initImagePicker);
  });
})();
