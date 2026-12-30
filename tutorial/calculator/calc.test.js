const test = require('node:test');
const assert = require('node:assert/strict');
const { initialState, press, keyFromEvent, compute, format } = require('./calc.js');

const run = (keys) => [...keys].reduce(press, initialState());
const show = (keys) => run(keys).display;

test('compute basic operations', () => {
  assert.equal(compute(2, '+', 3), 5);
  assert.equal(compute(2, '-', 3), -1);
  assert.equal(compute(2, '*', 3), 6);
  assert.equal(compute(6, '/', 3), 2);
});

test('compute throws on unknown operator', () => {
  assert.throws(() => compute(1, '%', 2));
});

test('format fixes floating point noise', () => {
  assert.equal(format(0.1 + 0.2), '0.3');
  assert.equal(format(-0), '0');
  assert.equal(format(Infinity), 'Error');
});

test('initial display is 0', () => assert.equal(initialState().display, '0'));

test('digit entry and leading zeros', () => {
  assert.equal(show('123'), '123');
  assert.equal(show('007'), '7');
  assert.equal(show('000'), '0');
});

test('decimal point', () => {
  assert.equal(show('1.5'), '1.5');
  assert.equal(show('1.5.5'), '1.55');
  assert.equal(show('.5'), '0.5');
  assert.equal(show('5+.5='), '5.5');
});

test('digit length is capped', () => {
  assert.equal(show('1'.repeat(20)).length, 15);
});

test('addition, subtraction, multiplication, division', () => {
  assert.equal(show('2+3='), '5');
  assert.equal(show('2-5='), '-3');
  assert.equal(show('4*2.5='), '10');
  assert.equal(show('9/4='), '2.25');
});

test('0.1 + 0.2 = 0.3', () => assert.equal(show('.1+.2='), '0.3'));

test('chained operations evaluate left to right', () => {
  assert.equal(show('2+3*4='), '20');
  assert.equal(show('2+3*'), '5');
  assert.equal(show('10-2-3='), '5');
});

test('changing operator before second operand replaces it', () => {
  assert.equal(show('5+*3='), '15');
});

test('division by zero shows Error', () => {
  assert.equal(show('5/0='), 'Error');
  assert.equal(show('0/0='), 'Error');
  assert.equal(show('5/0+'), 'Error');
  assert.equal(show('1+2/0*'), 'Error');
  assert.equal(show('5/0.0='), 'Error');
});

test('dividing zero by a number is fine', () => assert.equal(show('0/5='), '0'));

test('after Error, next input starts fresh', () => {
  assert.equal(show('5/0=7'), '7');
  assert.equal(show('5/0=+'), '0');
  assert.equal(show('5/0=.'), '0.');
});

test('clear resets everything', () => {
  assert.deepEqual(run('12+3C'), initialState());
  assert.equal(show('5/0=C'), '0');
  assert.equal(show('12+3C4='), '4');
});

test('result can be used in the next calculation', () => {
  assert.equal(show('2+3=*4='), '20');
});

test('typing a digit after equals starts a new number', () => {
  assert.equal(show('2+3=7'), '7');
});

test('equals with no pending operator keeps the number', () => {
  assert.equal(show('42='), '42');
  assert.equal(show('='), '0');
});

test('equals with operator but no second operand uses the display', () => {
  assert.equal(show('5+='), '10');
});

test('backspace', () => {
  const keys = (list) => list.reduce(press, initialState()).display;
  assert.equal(keys(['1', '2', '3', 'Backspace']), '12');
  assert.equal(keys(['1', 'Backspace']), '0');
  assert.equal(keys(['5', '+', 'Backspace']), '5');
});

test('unknown keys are ignored', () => {
  const s = run('12');
  assert.deepEqual(press(s, 'q'), s);
});

test('press does not mutate state', () => {
  const s = initialState();
  const copy = { ...s };
  press(s, '5');
  assert.deepEqual(s, copy);
});

test('keyboard mapping', () => {
  for (const d of '0123456789') assert.equal(keyFromEvent(d), d);
  assert.equal(keyFromEvent('+'), '+');
  assert.equal(keyFromEvent('-'), '-');
  assert.equal(keyFromEvent('*'), '*');
  assert.equal(keyFromEvent('x'), '*');
  assert.equal(keyFromEvent('/'), '/');
  assert.equal(keyFromEvent('.'), '.');
  assert.equal(keyFromEvent(','), '.');
  assert.equal(keyFromEvent('Enter'), '=');
  assert.equal(keyFromEvent('='), '=');
  assert.equal(keyFromEvent('Escape'), 'C');
  assert.equal(keyFromEvent('c'), 'C');
  assert.equal(keyFromEvent('Backspace'), 'Backspace');
  assert.equal(keyFromEvent('a'), null);
  assert.equal(keyFromEvent('Shift'), null);
});
