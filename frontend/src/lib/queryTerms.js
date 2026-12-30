// Split a keyword query into the terms worth highlighting, mirroring the API's
// websearch_to_tsquery parsing: "quoted phrases" stay together, bare words are
// matched independently, `or` is an operator, and `-term` is an exclusion.
export function queryTerms(q) {
  const src = String(q || '').replace(/[%*]/g, ' ');
  const terms = [];
  const re = /(-?)"([^"]*)"|(\S+)/g;
  let m;
  while ((m = re.exec(src))) {
    if (m[3] !== undefined) {
      const word = m[3].replace(/"/g, '');
      if (word.startsWith('-') || word.toLowerCase() === 'or') continue;
      terms.push(word.replace(/^[^\p{L}\p{N}]+|[^\p{L}\p{N}]+$/gu, ''));
    } else if (!m[1]) {
      terms.push(m[2].trim().replace(/\s+/g, ' '));
    }
  }
  return [...new Set(terms.map((t) => t.toLowerCase()).filter(Boolean))];
}

const escapeRe = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

// Case-insensitive pattern matching any term; phrase words tolerate any run of whitespace.
export function termsPattern(terms) {
  const list = (Array.isArray(terms) ? terms : [terms]).map((t) => String(t || '').trim()).filter(Boolean);
  if (!list.length) return null;
  const alts = list
    .sort((a, b) => b.length - a.length)
    .map((t) => t.split(/\s+/).map(escapeRe).join('\\s+'));
  return new RegExp(`(${alts.join('|')})`, 'gi');
}

// The terms found in `text`, in the order they were searched for.
export function matchedTerms(text, terms) {
  return (terms || []).filter((t) => matchesTerms(text, [t]));
}

// Phones type curly quotes by default, which the API reads as punctuation, so a
// phrase search would silently become a search for the separate words.
export function straightenQuotes(q) {
  return String(q || '').replace(/[\u201C\u201D\u201E\u201F]/g, '"');
}

// The query as prose: quotes the user typed become the quotation marks, and
// anything else is wrapped in a pair, so a phrase is never quoted twice.
export function quoteQuery(q) {
  const s = String(q || '').trim();
  if (!/"[^"]+"/.test(s)) return `\u201C${s}\u201D`;
  return s.replace(/"([^"]+)"/g, '\u201C$1\u201D');
}

export function matchesTerms(text, terms) {
  const re = termsPattern(terms);
  return !!(re && text && re.test(String(text)));
}
