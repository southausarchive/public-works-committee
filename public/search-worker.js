let contentIndex = null;
let sortedTerms = [];

function lowerBound(arr, target) {
  let lo = 0;
  let hi = arr.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    if (arr[mid] < target) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}

function searchIndex(query) {
  if (!contentIndex || !contentIndex.terms || !contentIndex.doc_ids) return [];
  const tokens = (query || '').toLowerCase().match(/[a-z0-9]{2,}/g) || [];
  if (tokens.length === 0) return [];

  let matchedIndices = null;
  const MAX_PREFIX_TERMS = 50;

  for (const qt of tokens) {
    const termMatches = new Set();
    let idx = lowerBound(sortedTerms, qt);
    let count = 0;

    while (idx < sortedTerms.length && sortedTerms[idx].startsWith(qt) && count < MAX_PREFIX_TERMS) {
      const postings = contentIndex.terms[sortedTerms[idx]];
      if (postings) {
        for (let i = 0; i < postings.length; i++) {
          termMatches.add(postings[i]);
        }
      }
      idx++;
      count++;
    }

    if (matchedIndices === null) {
      matchedIndices = termMatches;
    } else {
      const next = new Set();
      for (const m of matchedIndices) {
        if (termMatches.has(m)) next.add(m);
      }
      matchedIndices = next;
    }

    if (matchedIndices.size === 0) break;
  }

  const docIds = [];
  if (matchedIndices) {
    for (const i of matchedIndices) {
      if (contentIndex.doc_ids[i]) docIds.push(contentIndex.doc_ids[i]);
    }
  }
  return docIds;
}

self.onmessage = async (e) => {
  const msg = e.data || {};
  if (msg.type === 'load') {
    if (contentIndex) {
      self.postMessage({ type: 'loaded', docCount: contentIndex.doc_count || 0 });
      return;
    }
    try {
      const resp = await fetch('data/content-index.json');
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      contentIndex = await resp.json();
      sortedTerms = Object.keys(contentIndex.terms || {}).sort();
      self.postMessage({ type: 'loaded', docCount: contentIndex.doc_count || 0 });
    } catch (err) {
      self.postMessage({ type: 'error', message: err.message });
    }
  } else if (msg.type === 'search') {
    const docIds = searchIndex(msg.query);
    self.postMessage({ type: 'results', query: msg.query, docIds });
  }
};
