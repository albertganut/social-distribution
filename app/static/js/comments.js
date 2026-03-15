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
  let deleting = false;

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
    try {
      return await res.json();
    } catch (e) {
      throw new Error('Invalid response from server');
    }
  }

  async function postComment(text, contentType, parentFqid) {
    if (!CURRENT_AUTHOR_ID) throw new Error('Sign in to comment');
    const t = String(text || '').trim();
    if (!t) throw new Error('Comment cannot be empty');
    if (t.length > 2000) throw new Error('Comment is too long');
    const url = `${API_BASE}/api/authors/${CURRENT_AUTHOR_ID}/commented`;
    const body = { type: 'comment', comment: t, contentType: contentType || 'text/plain' };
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
    if (!commentFqid || typeof commentFqid !== 'string') throw new Error('Invalid comment');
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

  async function unlikeEntry() {
    if (!CURRENT_AUTHOR_ID) throw new Error('Sign in to unlike');
    const url = `${API_BASE}/api/authors/${CURRENT_AUTHOR_ID}/like`;
    const res = await fetch(url, fetchOptions('DELETE', { object: ENTRY_FQID }));
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.error || 'Failed to unlike');
    }
    return res.json().catch(() => ({}));
  }

  async function unlikeComment(commentFqid) {
    if (!CURRENT_AUTHOR_ID) throw new Error('Sign in to unlike');
    const url = `${API_BASE}/api/authors/${CURRENT_AUTHOR_ID}/like`;
    const res = await fetch(url, fetchOptions('DELETE', { object: commentFqid }));
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.error || 'Failed to unlike');
    }
    return res.json().catch(() => ({}));
  }

  async function deleteComment(commentFqid) {
    if (!CAN_DELETE_COMMENTS) throw new Error('Only the post author can delete comments');
    if (!commentFqid || typeof commentFqid !== 'string') throw new Error('Invalid comment');
    const encoded = encodeURIComponent(commentFqid);
    const url = `${API_BASE}/api/authors/${AUTHOR_ID}/entries/${ENTRY_UUID}/comments/${encoded}`;
    const res = await fetch(url, fetchOptions('DELETE'));
    if (res.status === 404) return { message: 'Comment already deleted' };
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.error || 'Failed to delete comment');
    }
    return res.json().catch(() => ({}));
  }

  async function fetchEntryLikes() {
    const url = `${API_BASE}/api/authors/${AUTHOR_ID}/entries/${ENTRY_UUID}/likes?page=1&size=100&_=${Date.now()}`;
    const res = await fetch(url, { credentials: 'same-origin', cache: 'no-store' });
    if (!res.ok) return { count: 0, hasLiked: false };
    let data;
    try {
      data = await res.json();
    } catch (e) {
      return { count: 0, hasLiked: false };
    }
    const src = (data && data.src) || [];
    const myFqid = CURRENT_AUTHOR_ID ? `${API_BASE}/api/authors/${CURRENT_AUTHOR_ID}` : '';
    const hasLiked = !!myFqid && Array.isArray(src) && src.some(l => {
      const aid = l && l.author && l.author.id;
      return aid === myFqid || (typeof aid === 'string' && aid.endsWith('/' + CURRENT_AUTHOR_ID));
    });
    return { count: (data && data.count) || 0, hasLiked };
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
    if (s == null || s === undefined) return '';
    const div = document.createElement('div');
    div.textContent = s;
    return div.innerHTML;
  }

  function safeAttr(s) {
    if (s == null || s === undefined) return '';
    return String(s).replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  }

  /** Build tree from flat list. Returns array of { comment, replies: [...] } */
  function buildTree(flat) {
    if (!Array.isArray(flat)) return [];
    const byId = {};
    flat.forEach(c => {
      if (c && c.id) byId[c.id] = { comment: c, replies: [] };
    });
    const roots = [];
    flat.forEach(c => {
      if (!c || !c.id) return;
      const node = byId[c.id];
      if (!node) return;
      if (c.parent && byId[c.parent]) {
        byId[c.parent].replies.push(node);
      } else {
        roots.push(node);
      }
    });
    const sortByDate = (a, b) => (new Date(b.comment.published) || 0) - (new Date(a.comment.published) || 0);
    roots.sort(sortByDate);
    roots.forEach(r => (r.replies || []).sort((a, b) => (new Date(a.comment.published) || 0) - (new Date(b.comment.published) || 0)));
    return roots;
  }

  function commentHasLiked(c) {
    if (!CURRENT_AUTHOR_ID || !c || !c.likes || !c.likes.src) return false;
    const myFqid = `${API_BASE}/api/authors/${CURRENT_AUTHOR_ID}`;
    return (c.likes.src || []).some(l => {
      const aid = l.author && l.author.id;
      return aid === myFqid || (typeof aid === 'string' && aid.endsWith('/' + CURRENT_AUTHOR_ID));
    });
  }

  function renderCommentNode(node, depth) {
    if (!node || !node.comment) return '';
    const c = node.comment;
    const cId = safeAttr(c.id);
    const likeCount = (c.likes && (c.likes.count ?? c.likes.length)) || 0;
    const canLike = !!CURRENT_AUTHOR_ID;
    const hasLiked = commentHasLiked(c);
    const canReply = !!CURRENT_AUTHOR_ID;
    const depthClass = depth > 0 ? ' comment-item-reply' : '';
    const indentStyle = depth > 0 ? ` style="margin-left: ${Math.min(Math.max(0, depth) * 20, 80)}px;"` : '';
    let repliesHtml = '';
    (node.replies || []).forEach(r => {
      repliesHtml += renderCommentNode(r, depth + 1);
    });
    const likedClass = hasLiked ? ' is-liked' : '';
    const likeTitle = hasLiked ? 'Unlike' : 'Like';
    const replyFormHtml = canReply ? `
      <div class="comment-reply-form" data-parent-fqid="${cId}" style="display:none;">
        <textarea class="comment-input comment-reply-input" rows="2" placeholder="Write a reply..." maxlength="2000"></textarea>
        <div class="comment-reply-actions">
          <button type="button" class="btn btn-primary btn-sm comment-reply-submit">Reply</button>
          <button type="button" class="btn btn-secondary btn-sm comment-reply-cancel">Cancel</button>
        </div>
      </div>
    ` : '';
    return `
      <div class="comment-item${depthClass}" data-comment-id="${cId}"${indentStyle}>
        <div class="comment-header">
          <span class="comment-author">${escapeHtml(authorDisplay(c.author))}</span>
          <span class="comment-date">${escapeHtml(formatDate(c.published))}</span>
        </div>
        <div class="comment-body">${escapeHtml(c.comment || '')}</div>
        <div class="comment-actions">
          <button type="button" class="comment-like-btn${likedClass}" data-comment-fqid="${cId}" data-has-liked="${hasLiked}" ${!canLike ? 'disabled' : ''} title="${likeTitle}">
            <svg class="comment-like-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
              <path d="M4.318 6.318a4.5 4.5 0 000 6.364L12 20.364l7.682-7.682a4.5 4.5 0 00-6.364-6.364L12 7.636l-1.318-1.318a4.5 4.5 0 00-6.364 0z"/>
            </svg>
            <span class="comment-like-count">${Math.max(0, parseInt(likeCount, 10) || 0)}</span>
          </button>
          ${canReply ? `<button type="button" class="comment-reply-btn" data-parent-fqid="${cId}">Reply</button>` : ''}
          ${CAN_DELETE_COMMENTS ? `<button type="button" class="comment-delete-btn" data-comment-fqid="${cId}" title="Delete comment">Delete</button>` : ''}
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
    if (!container) return;
    if (pagination) pagination.innerHTML = '';
    const count = data && (data.count ?? data.src?.length ?? 0);
    if (countEl) countEl.textContent = count + ' total';
    if (data && data.forbidden) {
      container.innerHTML = '<p class="comments-empty">Comments on this post are visible only to friends and comment authors.</p>';
      return;
    }
    const src = (data && data.src) ? data.src : [];
    if (!Array.isArray(src) || src.length === 0) {
      container.innerHTML = '<p class="comments-empty">No comments yet. Be the first to comment!</p>';
      return;
    }
    const tree = buildTree(src);
    container.innerHTML = tree.map(n => renderCommentNode(n, 0)).filter(Boolean).join('');
  }

  async function handleCommentClick(e) {
      const likeBtn = e.target.closest('.comment-like-btn:not([disabled])');
      if (likeBtn) {
        const fqid = likeBtn.dataset.commentFqid;
        if (!fqid) return;
        const hasLiked = likeBtn.dataset.hasLiked === 'true';
        likeBtn.disabled = true;
        try {
          if (hasLiked) {
            await unlikeComment(fqid);
          } else {
            await likeComment(fqid);
          }
          loadComments();
        } catch (err) {
          alert(err.message || (hasLiked ? 'Could not unlike' : 'Could not like'));
        } finally {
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
        if (text.length > 2000) {
          alert('Reply is too long (max 2000 characters)');
          return;
        }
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
      const deleteBtn = e.target.closest('.comment-delete-btn:not([disabled])');
      if (deleteBtn && CAN_DELETE_COMMENTS && !deleting) {
        const fqid = deleteBtn.dataset.commentFqid;
        if (!fqid) return;
        const item = deleteBtn.closest('.comment-item');
        if (!item) return;
        deleting = true;
        deleteBtn.disabled = true;
        item.style.opacity = '0.5';
        item.style.pointerEvents = 'none';
        try {
          await deleteComment(fqid);
          item.remove();
          const commentsContainer = document.getElementById('comments-list');
          const remaining = commentsContainer ? commentsContainer.querySelectorAll('.comment-item').length : 0;
          const countEl = document.getElementById('comments-count');
          if (countEl) countEl.textContent = remaining + ' total';
          if (commentsContainer && remaining === 0) {
            commentsContainer.innerHTML = '<p class="comments-empty">No comments yet. Be the first to comment!</p>';
          }
        } catch (err) {
          item.style.opacity = '';
          item.style.pointerEvents = '';
          deleteBtn.disabled = false;
          alert(err.message || 'Could not delete');
        } finally {
          deleting = false;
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

  function updateEntryLikeDisplay(count, hasLiked) {
    document.querySelectorAll('#entry-like-count, .entry-like-count-readonly').forEach(el => {
      el.textContent = count;
    });
    const btn = document.getElementById('entry-like-btn');
    if (btn) {
      if (hasLiked) {
        btn.classList.add('entry-like-btn-liked');
        btn.dataset.hasLiked = 'true';
        btn.title = 'Unlike this post';
      } else {
        btn.classList.remove('entry-like-btn-liked');
        btn.dataset.hasLiked = 'false';
        btn.title = 'Like this post';
      }
      btn.disabled = false;
    }
  }

  async function loadEntryLikes() {
    const countEl = document.getElementById('entry-like-count') || document.querySelector('.entry-like-count-readonly');
    if (!countEl) return;
    try {
      const data = await fetchEntryLikes();
      const count = (data && data.count) || 0;
      updateEntryLikeDisplay(count, data && data.hasLiked);
    } catch (_) {
      updateEntryLikeDisplay(0, false);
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
        const hasLiked = this.dataset.hasLiked === 'true';
        this.disabled = true;
        try {
          if (hasLiked) {
            await unlikeEntry();
          } else {
            await likeEntry();
          }
          loadEntryLikes();
        } catch (e) {
          alert(e.message || (hasLiked ? 'Could not unlike' : 'Could not like'));
        } finally {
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
        if (text.length > 2000) {
          alert('Comment is too long (max 2000 characters)');
          return false;
        }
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
