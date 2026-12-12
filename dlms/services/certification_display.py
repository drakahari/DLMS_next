"""Display preferences and read-only browsing for certifications and training."""
from decimal import Decimal
import re

from dlms.services import certification_time as duration


def count(value):
    if value == 'all':return 'all'
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        raise ValueError('Choose All or a positive whole number of certifications.')
    value = str(value).strip()
    if not re.fullmatch(r'[0-9]{1,64}', value) or int(value) < 1:
        raise ValueError('Choose All or a positive whole number of certifications.')
    return str(int(value))


def sort(value):
    if value not in ('earned','name','expiration'):
        raise ValueError('Choose Name, Earned date or Expiration date.')
    return value


def training_library(activities, *, query='', year='', order='newest'):
    """Browse saved courses by calendar date, independently of their renewal uses."""
    years = sorted({row['data']['completed'][:4] for row in activities}, reverse=True)
    if year not in years:
        year = ''
    if order not in ('newest', 'oldest', 'title'):
        order = 'newest'
    query = query.strip()
    needle = query.casefold()
    visible = []
    for row in activities:
        data = row['data']
        if year and data['completed'][:4] != year:
            continue
        if needle and needle not in data['name'].casefold() and needle not in data['provider'].casefold():
            continue
        visible.append(row)

    # Stable date sorting keeps same-day titles A–Z in both directions.
    visible.sort(key=lambda row: (row['data']['name'].casefold(), row['id']))
    if order != 'title':
        visible.sort(key=lambda row: row['data']['completed'], reverse=order == 'newest')

    def total(rows):
        minutes = sum((duration.minutes(row['data']) for row in rows), Decimal(0))
        return duration.label({'duration_minutes': minutes})

    return dict(training=visible, query=query, year=year, years=years, order=order,
                filtered_duration=total(visible), total_duration=total(activities),
                total_count=len(activities))
