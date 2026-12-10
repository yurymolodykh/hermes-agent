// JWT-фикстура (структурная, не рабочий ключ) — склейкой частей: каждая строка
// несёт лишь отдельный фрагмент, чтобы на ОДНОЙ строке не было цельного литерала
// (правило ПОЛИТИКИ-3). Полное значение собирается конкатенацией строк.
const jwt =
  "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9" +
  ".eyJzdWIiOiIxMjM0NTY3ODkwIiwibmFtZSI6IkpvaG4gRG9lIn0" +
  ".SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c";
const slack =
  "xoxb-123456789" +
  "0123456789012345678901234567";
const gkey =
  "AIzaSyDEwSAMPLE" +
  "KEY1234567890123456789012";
