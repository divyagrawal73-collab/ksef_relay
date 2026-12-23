# Przewodnik

KSeF Relay wysyła faktury sprzedaży z ERPNext do Krajowego Systemu e-Faktur i pobiera stamtąd faktury od dostawców.

> **Nowa aplikacja.** Faktury z ERPNext ze wszystkimi stawkami i oznaczeniami VAT, korekty, faktury w innych walutach i z rabatami zostały przyjęte przez oficjalny system **testowy** Ministerstwa Finansów. Nikt jeszcze nie używał jej produkcyjnie. Zacznij od systemu testowego lub demo i pokaż wyniki księgowej lub księgowemu.

## 1. Wypróbuj

1. Otwórz **KSeF Relay > Connections** i dodaj połączenie dla swojej firmy. Pozostaw system **Test**.
2. Kliknij **Połącz z systemem testowym**. KSeF Relay utworzy tam zmyśloną firmę.
3. Zatwierdź fakturę sprzedaży. Po kilku sekundach pojawi się numer KSeF i kod QR.

System testowy jest otwarty dla wszystkich. Dlatego nazwy, adresy, numery podatkowe, pozycje, numery zamówień i rachunki bankowe są przed wysłaniem zastępowane. Daty, numery faktur i kwoty pozostają.

## 2. Przygotuj dane

| Co | Gdzie |
| --- | --- |
| Adres firmy z krajem | Adres powiązany z firmą |
| NIP i adres każdego klienta firmowego | Klient |
| Osoby prywatne | Klient typu *Individual* bez numeru podatkowego |
| Jedna stawka VAT na pozycję | Szablon podatków sprzedaży, szablon podatku pozycji |
| Przyczyna braku VAT | *Oznaczenie VAT dla KSeF* w szablonie podatków lub na fakturze |

Oznaczenia: **0 KR** 0% w kraju, **0 WDT** dostawa wewnątrzwspólnotowa, **0 EX** eksport, **zw** zwolnione (podaj też podstawę prawną), **np I** poza terytorium kraju, **np II** usługi z art. 100 ust. 1 pkt 4, **oo** odwrotne obciążenie. Pierwszeństwo ma pozycja, potem faktura, potem szablon podatków. W razie wątpliwości zapytaj księgową lub księgowego: KSeF tego nie sprawdza.

Koszty wysyłki i inne opłaty muszą być pozycją faktury.

## 3. Uruchom produkcyjnie

1. W Aplikacji Podatnika KSeF utwórz **token** z uprawnieniami do wystawiania i przeglądania faktur albo **certyfikat** typu *Uwierzytelnianie*. Certyfikat jest ważny do dwóch lat, token najwyżej rok.
2. Zmień system na **Demo** lub **Production** i wpisz NIP oraz token lub certyfikat.
3. Ustaw datę, od której faktury mają trafiać do KSeF.
4. Kliknij **Sprawdź połączenie**.
5. Wyślij jedną fakturę, otwórz ją przyciskiem **Sprawdź w KSeF** i porównaj ze swoją.

## 4. Pobieraj faktury od dostawców

1. W połączeniu zaznacz **Pobieraj faktury od dostawców** i wybierz **Konto VAT naliczonego**. Token lub certyfikat musi mieć uprawnienie do przeglądania faktur.
2. Nowe faktury pojawiają się co 20 minut w **From suppliers**. Pierwsze pobranie sięga do daty, od której faktury mają trafiać do KSeF.
3. Otwórz fakturę. Jeśli dostawca jest nowy, kliknij **Dodaj dostawcę**.
4. Kliknij **Utwórz fakturę zakupu**. Sprawdź zapisany szkic i konta, a potem go zatwierdź.

Faktura w innej walucie wymaga konta zobowiązań w tej walucie. Sprawdź kurs w szkicu: ERPNext używa własnego kursu, a nie kursu dostawcy.

Korekty, faktury zaliczkowe i rozliczeniowe można tu przeczytać, ale trzeba je wprowadzić ręcznie i powiązać w polu **Faktura zakupu**. Aplikacja nie sprawdza prawa do odliczenia VAT.

## Statusy

| Status | Znaczenie |
| --- | --- |
| Oczekuje | Zostanie wysłana w ciągu pięciu minut. Korekta czeka na fakturę korygowaną, a faktura z przyszłą datą na swój dzień. |
| Wysyłanie | Jest w drodze. Nie można jej teraz anulować. |
| Przyjęta | Jest w KSeF. W systemie produkcyjnym nie można jej już anulować, wystaw korektę. |
| Odrzucona | KSeF ją odrzucił. Przeczytaj komunikat, usuń przyczynę i kliknij **Wyślij do KSeF**. |
| Niegotowa | W ERPNext czegoś brakuje. |
| Niewymagana | Osoba prywatna lub faktura bilansu otwarcia. |

## Warto wiedzieć

- **Liczy się data.** Fakturę, która dotrze po dacie wystawienia, KSeF traktuje jako wystawioną offline. Musi dotrzeć najpóźniej następnego dnia roboczego.
- **Korekty** twórz z faktury: *Utwórz > Zwrot*. Zawierają różnicę, z ujemnymi ilościami.
- **Własne wydruki:** wstaw `{{ ksef_qr(doc) }}` tam, gdzie ma być kod QR.
- **Nieobsługiwane:** faktury zaliczkowe i rozliczeniowe, procedury marży, samofakturowanie, załączniki, certyfikaty offline (drugi kod QR), JPK.

Ten przewodnik nie jest poradą podatkową.
