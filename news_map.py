import json
import re
from pathlib import Path

COUNTRIES = json.loads(Path(__file__).with_name('countries.json').read_text(encoding='utf-8'))['countries']
COUNTRIES['US']['name'] = 'United States'
COUNTRIES['CN']['name'] = 'China'
NAMES = {country['name'].casefold(): code for code, country in COUNTRIES.items()}
NAMES.update({'britain': 'GB', 'england': 'GB', 'türkiye': 'TR', 'czechia': 'CZ', 'indian': 'IN', 'indians': 'IN'})
ABBREVIATIONS = {'US': 'US', 'USA': 'US', 'U.S': 'US', 'UK': 'GB', 'U.K': 'GB', 'UAE': 'AE', 'NZ': 'NZ'}
COUNTRY_PATTERN = re.compile(
    r'\b(?:' + '|'.join(map(re.escape, ABBREVIATIONS)) + '|(?i:'
    + '|'.join(map(re.escape, sorted(NAMES, key=len, reverse=True))) + r'))\b'
)


def headline_countries(title):
    return [ABBREVIATIONS.get(word) or NAMES[word.casefold()] for word in COUNTRY_PATTERN.findall(title)]
