(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.Calc = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  const OPS = ['+', '-', '*', '/'];
  const MAX_DIGITS = 15;

  // Returns NaN for division by zero.
  function compute(a, op, b) {
    switch (op) {
      case '+': return a + b;
      case '-': return a - b;
      case '*': return a * b;
      case '/': return b === 0 ? NaN : a / b;
      default: throw new Error('Unknown operator: ' + op);
    }
  }

  function format(n) {
    if (!Number.isFinite(n)) return 'Error';
    const rounded = Number(n.toPrecision(12));
    return String(Object.is(rounded, -0) ? 0 : rounded);
  }

  function errorState() {
    return { display: 'Error', acc: null, op: null, fresh: true, error: true };
  }

  function initialState() {
    return { display: '0', acc: null, op: null, fresh: true, error: false };
  }

  function inputDigit(s, d) {
    if (s.fresh) return { ...s, display: d, fresh: false };
    if (s.display.replace(/[-.]/g, '').length >= MAX_DIGITS) return s;
    return { ...s, display: s.display === '0' ? d : s.display + d };
  }

  function inputDecimal(s) {
    if (s.fresh) return { ...s, display: '0.', fresh: false };
    if (s.display.includes('.')) return s;
    return { ...s, display: s.display + '.' };
  }

  function inputOperator(s, op) {
    const current = parseFloat(s.display);
    if (s.op && !s.fresh) {
      const result = compute(s.acc, s.op, current);
      if (Number.isNaN(result)) return errorState();
      const text = format(result);
      return { display: text, acc: parseFloat(text), op, fresh: true, error: false };
    }
    return { ...s, acc: current, op, fresh: true };
  }

  function equals(s) {
    if (!s.op) return { ...s, fresh: true };
    const result = compute(s.acc, s.op, parseFloat(s.display));
    if (Number.isNaN(result)) return errorState();
    return { display: format(result), acc: null, op: null, fresh: true, error: false };
  }

  function backspace(s) {
    if (s.fresh) return s;
    const next = s.display.slice(0, -1);
    return { ...s, display: next === '' || next === '-' ? '0' : next };
  }

  // Pure reducer: (state, key) -> new state. Keys: 0-9 . + - * / = C Backspace
  function press(state, key) {
    if (key === 'C') return initialState();
    if (state.error) state = initialState();
    if (/^[0-9]$/.test(key)) return inputDigit(state, key);
    if (key === '.') return inputDecimal(state);
    if (OPS.includes(key)) return inputOperator(state, key);
    if (key === '=') return equals(state);
    if (key === 'Backspace') return backspace(state);
    return state;
  }

  // Maps a KeyboardEvent.key value to a calculator key, or null if unmapped.
  function keyFromEvent(k) {
    if (/^[0-9]$/.test(k) || OPS.includes(k) || k === '.' || k === '=' || k === 'Backspace') return k;
    if (k === ',') return '.';
    if (k === 'Enter') return '=';
    if (k === 'Escape' || k === 'Delete' || k === 'c' || k === 'C') return 'C';
    if (k === 'x' || k === 'X') return '*';
    return null;
  }

  return { initialState, press, keyFromEvent, compute, format };
});
