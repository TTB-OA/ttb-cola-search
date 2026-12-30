import { useState } from 'react';
import Icon from './Icon.jsx';

// Mirrors what the API's websearch_to_tsquery accepts. AND and NOT are dropped as
// stop words, and * and parentheses as punctuation, so they are listed as
// unsupported rather than left for people to discover.
const TIPS = [
  ['napa cabernet', 'Every word, in any order'],
  ['"napa valley"', 'An exact phrase, with the words together and in order'],
  ['merlot or malbec', 'Either word'],
  ['merlot -blend', 'Leaves out records containing the word after the minus sign'],
  ['wine -"napa valley"', 'Leaves out a whole phrase'],
];

// A click-to-open disclosure rather than a hover tooltip: it has to work by touch
// and keyboard, and stay open while the query is being typed.
export default function SearchTips() {
  const [open, setOpen] = useState(false);
  return (
    <div className="search-tips">
      <div className="hint">
        Put words in "quotes" to find an exact phrase.{' '}
        <button
          type="button"
          className="linkbtn"
          aria-expanded={open}
          aria-controls="search-tips"
          onClick={() => setOpen(!open)}
        >
          {open ? 'Hide search tips' : 'More search tips'}
          <Icon name="chevDown" size={13} className={open ? 'flip' : ''} />
        </button>
      </div>
      <div id="search-tips" className="search-tips-panel" hidden={!open}>
        <dl>
          {TIPS.map(([example, meaning]) => (
            <div key={example}>
              <dt className="mono">{example}</dt>
              <dd>{meaning}</dd>
            </div>
          ))}
        </dl>
        <p>
          Searches match whole words and ignore common endings: <b>reserve</b> also finds <b>reserves</b>, but{' '}
          <b>cab</b> does not find <b>cabernet</b>. Capitalization does not matter.
        </p>
        <p>
          Wildcards (<span className="mono">*</span>), parentheses, and <b>NOT</b> are not supported. <b>AND</b> is not
          needed, because every word is already required.
        </p>
      </div>
    </div>
  );
}
