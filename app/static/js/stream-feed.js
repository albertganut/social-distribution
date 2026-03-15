/**
 * Stream/Explore feed: refresh like and comment counts when returning to the page.
 * Ensures counts stay up to date after liking, unliking, or commenting on an entry.
 */
(function() {
  const API_BASE = window.location.origin;

  function getEntryUuids() {
    const cards = document.querySelectorAll('.entry[data-entry-uuid]');
    return Array.from(cards).map(c => c.dataset.entryUuid).filter(Boolean);
  }

  function updateCard(card, likes, comments) {
    const hoverCounts = card.querySelectorAll('.entry-hover-stat .entry-hover-count');
    if (hoverCounts.length >= 2) {
      hoverCounts[0].textContent = likes;
      hoverCounts[1].textContent = comments;
    }
    const footerStats = card.querySelectorAll('.entry-footer-meta .entry-stat');
    if (footerStats.length >= 2) {
      const likeStat = footerStats[0];
      const commentStat = footerStats[1];
      const likeSvg = likeStat.querySelector('svg');
      const commentSvg = commentStat.querySelector('svg');
      const likeText = likeSvg && likeSvg.nextSibling;
      const commentText = commentSvg && commentSvg.nextSibling;
      if (likeText && likeText.nodeType === 3) likeText.textContent = likes;
      if (commentText && commentText.nodeType === 3) commentText.textContent = comments;
    }
  }

  function applyCounts(data) {
    if (!data || typeof data !== 'object') return;
    Object.keys(data).forEach(uuid => {
      const card = document.querySelector(`.entry[data-entry-uuid="${uuid}"]`);
      if (card) {
        const c = data[uuid] || { likes: 0, comments: 0 };
        updateCard(card, c.likes, c.comments);
      }
    });
  }

  function refreshCounts() {
    const uuids = getEntryUuids();
    if (uuids.length === 0) return;
    fetch(`${API_BASE}/api/entries/counts?uuids=${uuids.join(',')}&_=${Date.now()}`, {
      credentials: 'same-origin',
      cache: 'no-store'
    }).then(r => r.ok ? r.json() : {}).then(applyCounts).catch(() => {});
  }

  function init() {
    if (!document.querySelector('.entry[data-entry-uuid]')) return;
    window.addEventListener('pageshow', function(e) {
      if (e.persisted) refreshCounts();
    });
    document.addEventListener('visibilitychange', function() {
      if (document.visibilityState === 'visible') refreshCounts();
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
