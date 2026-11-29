# Eval report

All documents are synthetic. 'Baseline' = a regex parser, not AI; it is the floor a real model must beat.

## clean set, inputs=text: regex_baseline [BASELINE (not AI)]
- model: n/a, prompt v2, 69 documents

| field | accuracy |
|---|---|
| doc_type | 100% |
| date | 100% |
| total | 100% |
| counterparty | 100% |

| category | all fields correct | docs |
|---|---|---|
| clean | 100% | 69/69 |

## evalset set, inputs=text: chain(gemini,gemini_backup,groq) [AI]
- model: gemini=gemini-3.5-flash-lite,gemini_backup=gemini-3.5-flash-lite,groq=openai/gpt-oss-120b, prompt v2, 53 documents

| field | accuracy |
|---|---|
| doc_type | 100% |
| date | 100% |
| total | 100% |
| counterparty | 94% |

Issue detection (wrong year / wrong client / not a business doc): **100%**

| category | all fields correct | docs |
|---|---|---|
| british_text_date | 100% | 7/7 |
| clean | 100% | 20/20 |
| clean_img | 100% | 4/4 |
| junk | 100% | 4/4 |
| numeric_date | 100% | 7/7 |
| ocr_noise | 57% | 4/7 |
| ocr_noise_img | 100% | 4/4 |

Answered by: {'gemini': 53}

<details><summary>3 errors / misses</summary>

- doc23_sales_invoice_ocr_noise.txt: wrong counterparty got='Calder & Webb (5YN)' want='Calder & Webb (SYN)'
- doc26_sales_invoice_ocr_noise.txt: wrong counterparty got='Northgate Denta1 (SYN)' want='Northgate Dental (SYN)'
- doc29_sales_invoice_ocr_noise.txt: wrong counterparty got='Meridian Estates (5YN)' want='Meridian Estates (SYN)'

</details>

## evalset set, inputs=text: gemini [AI]
- model: gemini-3.5-flash-lite, prompt v2, 53 documents

| field | accuracy |
|---|---|
| doc_type | 100% |
| date | 100% |
| total | 100% |
| counterparty | 94% |

Issue detection (wrong year / wrong client / not a business doc): **100%**

| category | all fields correct | docs |
|---|---|---|
| british_text_date | 100% | 7/7 |
| clean | 100% | 20/20 |
| clean_img | 100% | 4/4 |
| junk | 100% | 4/4 |
| numeric_date | 100% | 7/7 |
| ocr_noise | 57% | 4/7 |
| ocr_noise_img | 100% | 4/4 |

Answered by: {'gemini': 53}

<details><summary>3 errors / misses</summary>

- doc23_sales_invoice_ocr_noise.txt: wrong counterparty got='Calder & Webb (5YN)' want='Calder & Webb (SYN)'
- doc26_sales_invoice_ocr_noise.txt: wrong counterparty got='Northgate Denta1 (SYN)' want='Northgate Dental (SYN)'
- doc29_sales_invoice_ocr_noise.txt: wrong counterparty got='Meridian Estates (5YN)' want='Meridian Estates (SYN)'

</details>

## evalset set, inputs=text: groq [AI]
- model: openai/gpt-oss-120b, prompt v2, 53 documents

| field | accuracy |
|---|---|
| doc_type | 85% |
| date | 84% |
| total | 84% |
| counterparty | 82% |

Issue detection (wrong year / wrong client / not a business doc): **85%**

| category | all fields correct | docs |
|---|---|---|
| british_text_date | 100% | 7/7 |
| clean | 100% | 20/20 |
| clean_img | 0% | 0/4 |
| junk | 100% | 4/4 |
| numeric_date | 100% | 7/7 |
| ocr_noise | 86% | 6/7 |
| ocr_noise_img | 0% | 0/4 |

Answered by: {'groq': 53}

<details><summary>9 errors / misses</summary>

- doc26_sales_invoice_ocr_noise.txt: wrong counterparty got='Northgate Denta1 (SYN)' want='Northgate Dental (SYN)'
- doc30_sales_invoice_clean_img.png: wrong doc_type got='other' want='sales_invoice'; date got=None want='2026-02-21'; total got=None want=181.12; counterparty got=None want='Northgate Dental (SYN)'
- doc31_purchase_invoice_clean_img.png: wrong doc_type got='other' want='purchase_invoice'; date got=None want='2026-01-14'; total got=None want=744.45; counterparty got=None want='Toolstation (SYN)'
- doc32_purchase_receipt_ocr_noise_img.png: wrong doc_type got='other' want='purchase_receipt'; date got=None want='2025-10-26'; total got=None want=2593.26; counterparty got=None want='Toolstation (SYN)'
- doc33_sales_invoice_ocr_noise_img.png: wrong doc_type got='other' want='sales_invoice'; date got=None want='2026-01-27'; total got=None want=1994.8; counterparty got=None want='Calder & Webb (SYN)'
- doc34_purchase_invoice_ocr_noise_img.png: wrong doc_type got='other' want='purchase_invoice'; date got=None want='2025-04-20'; total got=None want=448.08; counterparty got=None want='Toolstation (SYN)'
- doc35_purchase_receipt_ocr_noise_img.png: wrong doc_type got='other' want='purchase_receipt'; date got=None want='2025-09-04'; total got=None want=1517.93; counterparty got=None want='Adobe Subscription (SYN)'
- doc36_sales_invoice_clean_img.png: wrong doc_type got='other' want='sales_invoice'; date got=None want='2025-10-07'; total got=None want=1815.93; counterparty got=None want='Calder & Webb (SYN)'
- doc37_purchase_invoice_clean_img.png: wrong doc_type got='other' want='purchase_invoice'; date got=None want='2025-08-23'; total got=None want=344.72; counterparty got=None want='Shell Fuel (SYN)'

</details>

## evalset set, inputs=text: regex_baseline [BASELINE (not AI)]
- model: n/a, prompt v2, 53 documents

| field | accuracy |
|---|---|
| doc_type | 66% |
| date | 55% |
| total | 55% |
| counterparty | 74% |

Issue detection (wrong year / wrong client / not a business doc): **77%**

| category | all fields correct | docs |
|---|---|---|
| british_text_date | 0% | 0/7 |
| clean | 100% | 20/20 |
| clean_img | 0% | 0/4 |
| junk | 0% | 0/4 |
| numeric_date | 0% | 0/7 |
| ocr_noise | 0% | 0/7 |
| ocr_noise_img | 0% | 0/4 |

<details><summary>33 errors / misses</summary>

- doc09_sales_invoice_british_text_date.txt: wrong ['date', 'total']
- doc10_purchase_invoice_british_text_date.txt: wrong ['date', 'total']
- doc11_purchase_receipt_british_text_date.txt: wrong ['date', 'total']
- doc12_sales_invoice_british_text_date.txt: wrong ['date', 'total']
- doc13_purchase_invoice_british_text_date.txt: wrong ['date', 'total']
- doc14_purchase_receipt_british_text_date.txt: wrong ['date', 'total']
- doc15_sales_invoice_british_text_date.txt: wrong ['date', 'total']
- doc16_sales_invoice_numeric_date.txt: wrong ['date']
- doc17_purchase_invoice_numeric_date.txt: wrong ['date']
- doc18_purchase_receipt_numeric_date.txt: wrong ['date']
- doc19_sales_invoice_numeric_date.txt: wrong ['date']
- doc20_purchase_invoice_numeric_date.txt: wrong ['date']
- doc21_purchase_receipt_numeric_date.txt: wrong ['date']
- doc22_sales_invoice_numeric_date.txt: wrong ['date']
- doc23_sales_invoice_ocr_noise.txt: wrong ['doc_type', 'total', 'counterparty']
- doc24_purchase_invoice_ocr_noise.txt: wrong ['doc_type', 'total']
- doc25_purchase_receipt_ocr_noise.txt: wrong ['total']
- doc26_sales_invoice_ocr_noise.txt: wrong ['doc_type', 'total', 'counterparty']
- doc27_purchase_invoice_ocr_noise.txt: wrong ['doc_type', 'total', 'counterparty']
- doc28_purchase_receipt_ocr_noise.txt: wrong ['doc_type', 'total', 'counterparty']
- doc29_sales_invoice_ocr_noise.txt: wrong ['doc_type', 'total', 'counterparty']
- doc30_sales_invoice_clean_img.png: wrong ['doc_type', 'date', 'total', 'counterparty']
- doc31_purchase_invoice_clean_img.png: wrong ['doc_type', 'date', 'total', 'counterparty']
- doc32_purchase_receipt_ocr_noise_img.png: wrong ['doc_type', 'date', 'total', 'counterparty']
- doc33_sales_invoice_ocr_noise_img.png: wrong ['doc_type', 'date', 'total', 'counterparty']
- doc34_purchase_invoice_ocr_noise_img.png: wrong ['doc_type', 'date', 'total', 'counterparty']
- doc35_purchase_receipt_ocr_noise_img.png: wrong ['doc_type', 'date', 'total', 'counterparty']
- doc36_sales_invoice_clean_img.png: wrong ['doc_type', 'date', 'total', 'counterparty']
- doc37_purchase_invoice_clean_img.png: wrong ['doc_type', 'date', 'total', 'counterparty']
- doc50_other_junk.txt: wrong ['doc_type']
- doc51_other_junk.txt: wrong ['doc_type']
- doc52_other_junk.txt: wrong ['doc_type']
- doc53_other_junk.txt: wrong ['doc_type']

</details>
