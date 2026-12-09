// Тестовый образец: НАСТОЯЩИЙ секрет-признак (не рабочий ключ, только фикстура).
// Каждая строка несёт один тип из secret_scan.py PATTERNS. Сканер должен
// заблокировать этот файл с указанием строки и типа.
const creds = {
  aws:    "AKIAIOSFODNN7EXAMPLE",              // line 6  aws-access-key
  github: "ghp_0123456789abcdefghijklmnopqrstuvwxyzABCD", // line 7 github-pat
  sk:     "sk-abC1234567890abcdefghijklmnopqrstuvwxyz",   // line 8 provider-api-key
};
