// A menu to see the demo in light or dark, whatever the computer is set to.
const menu = document.body.appendChild(document.createElement('select'));
menu.ariaLabel = 'Demo brightness';
menu.append(new Option('Auto', 'light dark'), new Option('Light', 'light'), new Option('Dark', 'dark'));
menu.style.cssText = 'position:fixed;right:12px;bottom:12px;z-index:9;box-shadow:0 4px 16px #0003';
menu.value = localStorage.getItem('demo.brightness') ?? 'light dark';

function apply() {
  document.documentElement.style.colorScheme = menu.value;
  localStorage.setItem('demo.brightness', menu.value);
}
menu.addEventListener('change', apply);
apply();
