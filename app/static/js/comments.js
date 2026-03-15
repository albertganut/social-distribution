/**
 * Comments and likes UI for entry detail page.
 * Supports nested replies, liking comments at any depth.
 */
(function() {
  const API_BASE = window.ENTRY_DETAIL_CONFIG?.apiBase || '';
  const ENTRY_FQID = window.ENTRY_DETAIL_CONFIG?.entryFqid || '';
  const AUTHOR_ID = window.ENTRY_DETAIL_CONFIG?.authorId || '';
  const ENTRY_UUID = window.ENTRY_DETAIL_CONFIG?.entryUuid || '';
  const CURRENT_AUTHOR_ID = window.ENTRY_DETAIL_CONFIG?.currentAuthorId || null;
  const CAN_DELETE_COMMENTS = window.ENTRY_DETAIL_CONFIG?.canDeleteComments || false;

  let submitting = false;

  function getCsrfToken() {
    return document.querySelector('[name=csrfmiddlewaretoken]')?.value || '';
  }

  function fetchOptions(method, body) {
    const opts = { method, credentials: 'same-origin', headers: { 'Content-Type': 'application/json' } };
    const csrf = getCsrfToken();
    if (csrf) opts.headers['X-CSRFToken'] = csrf;
    if (body) opts.body = JSON.stringify(body);
    return opts;
  }

  async function fetchComments() {
    const url = `${API_BASE}/api/authors/${AUTHOR_ID}/entries/${ENTRY_UUID}/comments?nested=1`;
    const res = await fetch(url, { credentials: 'same-origin' });
    if (res.status === 403) return { count: 0, src: [], forbidden: true };
    if (!res.ok) throw new Error('Failed to load comments');
    return res.json();
  }

  async function postComment(text, contentType, parentFqid) {
    if (!CURRENT_AUTHOR_ID) throw new Error('Sign in to comment');
    const url = `${API_BASE}/api/authors/${CURRENT_AUTHOR_ID}/commented`;
    const body = { type: 'comment', comment: text, contentType: contentType || 'text/plain' };
    if (parentFqid) {
      body.parent = parentFqid;
    } else {
      body.entry = ENTRY_FQID;
    }
    const res = await fetch(url, fetchOptions('POST', body));
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.error || 'Failed to post comment');
    }
    return res.json();
  }

  async function likeComment(commentFqid) {
    if (!CURRENT_AUTHOR_ID) throw new Error('Sign in to like');
    const url = `${API_BASE}/api/authors/${CURRENT_AUTHOR_ID}/like`;
    const res = await fetch(url, fetchOptions('POST', { object: commentFqid }));
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.error || 'Failed to like');
    }
    return res.json();
  }

  async function likeEntry() {
    if (!CURRENT_AUTHOR_ID) throw new Error('Sign in to like');
    const url = `${API_BASE}/api/authors/${CURRENT_AUTHOR_ID}/like`;
    const res = await fetch(url, fetchOptions('POST', { object: ENTRY_FQID }));
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.error || 'Failed to like');
    }
    return res.json();
  }

  async function deleteComment(commentFqid) {
    if (!CAN_DELETE_COMMENTS) throw new Error('Only the post author can delete comments');
    const encoded = encodeURIComponent(commentFqid);
    const url = `${API_BASE}/api/authors/${AUTHOR_ID}/entries/${ENTRY_UUID}/comments/${encoded}`;
    const res = await fetch(url, fetchOptions('DELETE'));
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.error || 'Failed to delete comment');
    }
    return res.json();
  }

  async function fetchEntryLikes() {
    const url = `${API_BASE}/api/authors/${AUTHOR_ID}/entries/${ENTRY_UUID}/likes?page=1&size=100`;
    const res = await fetch(url, { credentials: 'same-origin' });
    if (!res.ok) return { count: 0, hasLiked: false };
    const data = await res.json();
    const src = data.src || [];
    const myFqid = CURRENT_AUTHOR_ID ? `${API_BASE}/api/authors/${CURRENT_AUTHOR_ID}` : '';
    const hasLiked = !!myFqid && src.some(l => {
      const aid = l.author && l.author.id;
      return aid === myFqid || (typeof aid === 'string' && aid.endsWith('/' + CURRENT_AUTHOR_ID));
    });
    return { count: data.count || 0, hasLiked };
  }

  function formatDate(iso) {
    try {
      const d = new Date(iso);
      return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' });
    } catch (_) { return iso; }
  }

  function authorDisplay(author) {
    if (!author) return 'Unknown';
    return author.displayName || author.id?.split('/').pop() || 'Unknown';
  }

  function escapeHtml(s) {
    const div = document.createElement('div');
    div.textContent = s;
    return div.innerHTML;
  }

  /** Build tree from flat list. Returns array of { comment, replies: [...] } */
  function buildTree(flat) {
    const byId = {};
    flat.forEach(c => { byId[c.id] = { comment: c, replies: [] }; });
    const roots = [];
    flat.forEach(c => {
      const node = byId[c.id];
      if (c.parent) {
        const parentNode = byId[c.parent];
        if (parentNode) parentNode.replies.push(node);
        else roots.push(node);
      } else {
        roots.push(node);
      }
    });
    roots.sort((a, b) => new Date(b.comment.published) - new Date(a.comment.published));
    roots.forEach(r => r.replies.sort((a, b) => new Date(a.comment.published) - new Date(b.comment.published)));
    return roots;
  }

  function renderCommentNode(node, depth) {
    const c = node.comment;
    const likeCount = (c.likes && c.likes.count) || 0;
    const canLike = !!CURRENT_AUTHOR_ID;
    const canReply = !!CURRENT_AUTHOR_ID;
    const depthClass = depth > 0 ? ' comment-item-reply' : '';
    const indentStyle = depth > 0 ? ` style="margin-left: ${Math.min(depth * 20, 80)}px;"` : '';
    let repliesHtml = '';
    node.replies.forEach(r => {
      repliesHtml += renderCommentNode(r, depth + 1);
    });
    const replyFormHtml = canReply ? `
      <div class="comment-reply-form" data-parent-fqid="${(c.id || '').replace(/"/g, '&quot;')}" style="display:none;">
        <textarea class="comment-input comment-reply-input" rows="2" placeholder="Write a reply..."></textarea>
        <div class="comment-reply-actions">
          <button type="button" class="btn btn-primary btn-sm comment-reply-submit">Reply</button>
          <button type="button" class="btn btn-secondary btn-sm comment-reply-cancel">Cancel</button>
        </div>
      </div>
    ` : '';
    return `
      <div class="comment-item${depthClass}" data-comment-id="${(c.id || '').replace(/"/g, '&quot;')}"${indentStyle}>
        <div class="comment-header">
          <span class="comment-author">${authorDisplay(c.author)}</span>
          <span class="comment-date">${formatDate(c.published)}</span>
        </div>
        <div class="comment-body">${escapeHtml(c.comment || '')}</div>
        <div class="comment-actions">
          <button type="button" class="comment-like-btn" data-comment-fqid="${(c.id || '').replace(/"/g, '&quot;')}" ${!canLike ? 'disabled' : ''} title="Like">
            <svg class="comment-like-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
              <path d="M4.318 6.318a4.5 4.5 0 000 6.364L12 20.364l7.682-7.682a4.5 4.5 0 00-6.364-6.364L12 7.636l-1.318-1.318a4.5 4.5 0 00-6.364 0z"/>
            </svg>
            <span class="comment-like-count">${likeCount}</span>
          </button>
          ${canReply ? `<button type="button" class="comment-reply-btn" data-parent-fqid="${(c.id || '').replace(/"/g, '&quot;')}">Reply</button>` : ''}
          ${CAN_DELETE_COMMENTS ? `<button type="button" class="comment-delete-btn" data-comment-fqid="${(c.id || '').replace(/"/g, '&quot;')}" title="Delete comment">Delete</button>` : ''}
        </div>
        ${replyFormHtml}
        ${repliesHtml ? `<div class="comment-replies">${repliesHtml}</div>` : ''}
      </div>
    `;
  }

  function renderComments(data) {
    const container = document.getElementById('comments-list');
    const countEl = document.getElementById('comments-count');
    const pagination = document.getElementById('comments-pagination');
    if (pagination) pagination.innerHTML = '';
    if (countEl && data.count !== undefined) countEl.textContent = data.count + ' total';
    if (!container) return;
    if (data.forbidden) {
      container.innerHTML = '<p class="comments-empty">Comments on this post are visible only to friends and comment authors.</p>';
      return;
    }
    const src = data.src || [];
    if (src.length === 0) {
      container.innerHTML = '<p class="comments-empty">No comments yet. Be the first to comment!</p>';
      return;
    }
    const tree = buildTree(src);
    container.innerHTML = tree.map(n => renderCommentNode(n, 0)).join('');
  }

  async function handleCommentClick(e) {
      const likeBtn = e.target.closest('.comment-like-btn:not([disabled])');
      if (likeBtn) {
        const fqid = likeBtn.dataset.commentFqid;
        if (!fqid) return;
        likeBtn.disabled = true;
        try {
          await likeComment(fqid);
          loadComments();
        } catch (err) {
          alert(err.message || 'Could not like');
          likeBtn.disabled = false;
        }
        return;
      }
      const replyBtn = e.target.closest('.comment-reply-btn');
      if (replyBtn) {
        const item = replyBtn.closest('.comment-item');
        const form = item && item.querySelector('.comment-reply-form');
        document.querySelectorAll('.comment-reply-form').forEach(f => { f.style.display = 'none'; });
        if (form) form.style.display = 'block';
        const input = form && form.querySelector('.comment-reply-input');
        if (input) input.focus();
        return;
      }
      const cancelBtn = e.target.closest('.comment-reply-cancel');
      if (cancelBtn) {
        const form = cancelBtn.closest('.comment-reply-form');
        if (form) {
          form.style.display = 'none';
          const input = form.querySelector('.comment-reply-input');
          if (input) input.value = '';
        }
        return;
      }
      const submitBtn = e.target.closest('.comment-reply-submit');
      if (submitBtn) {
        if (submitting) return;
        const form = submitBtn.closest('.comment-reply-form');
        const parentFqid = form && form.dataset.parentFqid;
        const input = form && form.querySelector('.comment-reply-input');
        const text = (input && input.value || '').trim();
        if (!text || !parentFqid) return;
        submitting = true;
        submitBtn.disabled = true;
        try {
          await postComment(text, 'text/plain', parentFqid);
          if (input) input.value = '';
          if (form) form.style.display = 'none';
          loadComments();
        } catch (err) {
          alert(err.message || 'Could not post reply');
        } finally {
          submitting = false;
          submitBtn.disabled = false;
        }
        return;
      }
      const deleteBtn = e.target.closest('.comment-delete-btn');
      if (deleteBtn && CAN_DELETE_COMMENTS) {
        const fqid = deleteBtn.dataset.commentFqid;
        if (!fqid) return;
        const item = deleteBtn.closest('.comment-item');
        if (!item) return;
        item.style.opacity = '0.5';
        item.style.pointerEvents = 'none';
        try {
          await deleteComment(fqid);
          item.remove();
          loadComments(true);
        } catch (err) {
          item.style.opacity = '';
          item.style.pointerEvents = '';
          alert(err.message || 'Could not delete');
        }
        return;
      }
  }

  async function loadComments(silent) {
    const container = document.getElementById('comments-list');
    const loader = document.getElementById('comments-loader');
    if (loader && !silent) loader.style.display = 'block';
    try {
      const data = await fetchComments();
      renderComments(data);
    } catch (e) {
      if (container) container.innerHTML = '<p class="comments-error">Could not load comments.</p>';
    } finally {
      if (loader) loader.style.display = 'none';
    }
  }

  async function loadEntryLikes() {
    const countEl = document.getElementById('entry-like-count');
    const btn = document.getElementById('entry-like-btn');
    if (!countEl) return;
    try {
      const data = await fetchEntryLikes();
      countEl.textContent = data.count || 0;
      if (btn) {
        if (data.hasLiked) {
          btn.classList.add('entry-like-btn-liked');
          btn.disabled = true;
        } else {
          btn.classList.remove('entry-like-btn-liked');
          btn.disabled = false;
        }
      }
    } catch (_) {
      countEl.textContent = '0';
    }
  }

  function init() {
    if (!API_BASE || !ENTRY_FQID || !AUTHOR_ID || !ENTRY_UUID) return;
    const commentsContainer = document.getElementById('comments-list');
    if (commentsContainer && !commentsContainer.dataset.listenersAttached) {
      commentsContainer.dataset.listenersAttached = '1';
      commentsContainer.addEventListener('click', function(e) {
        handleCommentClick(e);
      });
    }
    loadComments();
    loadEntryLikes();
    const entryLikeBtn = document.getElementById('entry-like-btn');
    if (entryLikeBtn && CURRENT_AUTHOR_ID) {
      entryLikeBtn.onclick = async function() {
        this.disabled = true;
        try {
          await likeEntry();
          loadEntryLikes();
        } catch (e) {
          alert(e.message || 'Could not like');
          this.disabled = false;
        }
      };
    }
    const form = document.getElementById('comment-form');
    if (form && CURRENT_AUTHOR_ID) {
      form.onsubmit = async function(e) {
        e.preventDefault();
        if (submitting) return false;
        const textarea = form.querySelector('[name=comment_text]');
        const text = (textarea && textarea.value || '').trim();
        if (!text) return false;
        submitting = true;
        const submitBtn = form.querySelector('button[type=submit]');
        if (submitBtn) submitBtn.disabled = true;
        try {
          await postComment(text);
          textarea.value = '';
          loadComments();
        } catch (err) {
          alert(err.message || 'Could not post comment');
        } finally {
          submitting = false;
          if (submitBtn) submitBtn.disabled = false;
        }
        return false;
      };
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
