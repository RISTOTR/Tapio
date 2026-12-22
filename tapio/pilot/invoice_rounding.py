"""Read-only Elenia rounding adapter; original gross totals must reconcile exactly."""

import re
from decimal import Decimal

from data_pipeline.documents.base import DATE, NUM, Line, day, dec, flat, require


def elenia_rounding(pages):
    text, head = flat("\n".join(pages)), flat(pages[0])
    if "Elenia Verkko Oyj" not in text:
        return None
    try:
        header = require(r"Laskun numero Laskun päivämäärä\n.*?(\d{8,}) (" + DATE + ")", head)
        rate = dec(require(r"Lasku sisältää (" + NUM + r") % arvonlisäveroa", text)[1])
        net = dec(require(r"Arvonlisäveroton summa (" + NUM + ")", text)[1])
        vat = dec(require(r"Lasku sisältää " + NUM + r" % arvonlisäveroa (" + NUM + ")", text)[1])
        gross = dec(require(r"Eräpäivä " + DATE + r" Euro (" + NUM + ")", head)[1])
        lines, energy = [], []
        for page, raw in enumerate(pages, 1):
            for block in re.split(r"(?=Käyttöpaikka \d{18},)", flat(raw))[1:]:
                if "KULUTUSLASKU" not in block:
                    continue
                usage = require(r"Käyttöpaikka (\d{18})", block)[1]
                product = require(r"Verkkopalvelu Elenia Verkko Oyj, (.+)", block)[1]
                dates = require(r"(" + DATE + r") - (" + DATE + ")", block)
                pattern = (
                    rf"^(Perusmaksu|Talviarkipäiväsiirto|Muun ajan siirto|"
                    rf"Sähkövero \(veroluokka \d\)|Tuotannon siirto) "
                    rf"({NUM}) (kk|kWh) ({NUM}) (¤/kk|snt/kWh) ({NUM}) ({NUM}) ({NUM}) ¤$"
                )
                section = []
                for m in re.finditer(pattern, block, re.M):
                    divisor = 100 if m[5] == "snt/kWh" else 1
                    section.append(
                        Line(
                            description=m[1],
                            quantity=dec(m[2]),
                            unit=m[3],
                            unit_price_eur=dec(m[4]) / divisor,
                            printed_price_quantum=Decimal(1).scaleb(dec(m[4]).as_tuple().exponent)
                            / divisor,
                            net_amount_eur=dec(m[6]),
                            vat_amount_eur=dec(m[7]),
                            gross_amount_eur=dec(m[8]),
                            vat_rate=rate,
                            page=page,
                            usage_point=usage,
                            price_basis="gross",
                        )
                    )
                if len(section) != (2 if product == "Tuotannon siirto" else 4):
                    return None
                printed = require(
                    r"^YHTEENSÄ (" + NUM + ") (" + NUM + ") (" + NUM + ") ¤", block, re.M
                )
                sums = [
                    sum((getattr(line, f) for line in section), Decimal(0))
                    for f in ["net_amount_eur", "vat_amount_eur", "gross_amount_eur"]
                ]
                expected = list(map(dec, printed.groups()))
                if expected[0] + expected[1] != expected[2] or sums[2] != expected[2]:
                    return None
                if any(abs(sums[i] - expected[i]) > Decimal(".01") for i in (0, 1)):
                    return None
                lines.extend(section)
                energy.append(
                    dict(
                        usage_point=usage,
                        period_start=str(day(dates[1])),
                        period_end=str(day(dates[2])),
                        product=product,
                        page=page,
                    )
                )
        if not lines or net + vat != gross or sum(x.gross_amount_eur for x in lines) != gross:
            return None
        delta_net = sum(x.net_amount_eur for x in lines) - net
        delta_vat = sum(x.vat_amount_eur for x in lines) - vat
        if abs(delta_net) > Decimal(".01") or delta_net + delta_vat != 0:
            return None
        return dict(
            vendor="Elenia Verkko Oyj",
            date=str(day(header[2])),
            invoice_number=header[1],
            invoice_type="Invoice",
            currency="EUR",
            total_eur=str(gross),
            subtotal_eur=str(net),
            vat_eur=str(vat),
            parser_version="elenia-readonly-rounding-1",
            authority="Printed invoice facts; gross reconciled, net/VAT rounding within one cent",
            rounding_net_eur=str(delta_net),
            rounding_vat_eur=str(delta_vat),
            line_items=[x.model_dump(mode="json") for x in lines],
            energy=energy,
        )
    except (ValueError, ArithmeticError, IndexError):
        return None
