from __future__ import annotations

import unittest

from factory_rfq.trial.owner_reply_policy import (
    OwnerReplyCommitment,
    OwnerReplyPolicy,
    OwnerReplyRoute,
)


class OwnerReplyPolicyTests(unittest.TestCase):
    def test_explicit_unit_price_requires_the_formal_quote_route(self) -> None:
        decision = OwnerReplyPolicy().evaluate("这批单价为 18.50 元/件。")

        self.assertEqual(decision.route, OwnerReplyRoute.FORMAL_QUOTE_REQUIRED)
        self.assertIn(OwnerReplyCommitment.PRICE, decision.commitments)
        self.assertIn(OwnerReplyCommitment.CURRENCY, decision.commitments)
        self.assertTrue(decision.requires_formal_quote)
        self.assertFalse(decision.allows_ordinary_reply)

    def test_quantity_delivery_and_drawing_numbers_remain_ordinary_reply_content(
        self,
    ) -> None:
        ordinary_replies = (
            "已记录数量1000件，预计15天交付。",
            "尺寸为 Ø45×120 mm，公差 ±0.02 mm。",
            "材料6061-T6，螺纹M42×4(P1)-6g，粗糙度Ra 2.5。",
            "图纸中材料为6061铝合金，含M42螺纹和#120喷砂要求。",
            "图纸分析完成，可以报价。数量100件，交期15天。",
        )

        for body in ordinary_replies:
            with self.subTest(body=body):
                decision = OwnerReplyPolicy().evaluate(body)
                self.assertEqual(decision.route, OwnerReplyRoute.ORDINARY_REPLY)
                self.assertEqual(decision.commitments, ())
                self.assertTrue(decision.allows_ordinary_reply)

    def test_currency_commitment_requires_the_formal_quote_route_without_an_amount(
        self,
    ) -> None:
        for body in (
            "本次结算币种为 CNY。",
            "本次按人民币结算。",
            "本次按美金结算。",
        ):
            with self.subTest(body=body):
                decision = OwnerReplyPolicy().evaluate(body)
                self.assertEqual(
                    decision.route,
                    OwnerReplyRoute.FORMAL_QUOTE_REQUIRED,
                )
                self.assertEqual(
                    decision.commitments,
                    (OwnerReplyCommitment.CURRENCY,),
                )

    def test_currency_amount_pairs_are_typed_as_price_and_currency_commitments(
        self,
    ) -> None:
        for body in (
            "单价 USD 25.00/件。",
            "每件 25 USD。",
            "含税总价：¥3,000。",
        ):
            with self.subTest(body=body):
                decision = OwnerReplyPolicy().evaluate(body)
                self.assertEqual(
                    decision.commitments,
                    (
                        OwnerReplyCommitment.PRICE,
                        OwnerReplyCommitment.CURRENCY,
                    ),
                )

    def test_chinese_written_amount_is_still_a_price_commitment(self) -> None:
        decision = OwnerReplyPolicy().evaluate("本批总价三千元整。")

        self.assertEqual(
            decision.commitments,
            (
                OwnerReplyCommitment.PRICE,
                OwnerReplyCommitment.CURRENCY,
            ),
        )

    def test_explicit_price_field_does_not_need_a_currency_to_be_blocked(self) -> None:
        for body in (
            "单价暂定 18.5，最终以正式报价为准。",
            "Unit price: 25 per piece.",
        ):
            with self.subTest(body=body):
                decision = OwnerReplyPolicy().evaluate(body)
                self.assertEqual(
                    decision.commitments,
                    (OwnerReplyCommitment.PRICE,),
                )

    def test_common_commercial_promises_require_formal_quote(self) -> None:
        for body in (
            "可以按88/件做。",
            "给您做到18.5/件。",
            "可以按88做。",
            "给您做到88。",
            "88可以做。",
            "We can do 88 per piece.",
            "At 88 apiece, this works for us.",
            "We can make it eighty-eight each.",
            "Our price is eighty eight.",
            "We can settle at eighty eight.",
            "八十八没问题，这单可以接。",
            "这次就算八十八。",
            "We can give a 10% discount.",
            "The discount is ten percent.",
            "Price goes down by 5%.",
            "可以优惠10%。",
            "价格下调5%。",
            "给你打九折。",
            "捌拾捌元。",
            "Let us do eight dollars.",
            "本次按澳元结算。",
            "Currency will be AUD.",
            "支持微信支付。",
            "用支付宝付款。",
            "现金结算，先款后货，发货前付清。",
            "报价有效一周。",
            "Quote expires tomorrow.",
            "We can take 10% off.",
            "Ten percent off for this order.",
            "优惠五个点。",
            "给你九折。",
            "这个价格可以，就按客户说的做。",
            "价格没问题，可以安排。",
            "按你说的价做。",
            "Price is fine, proceed.",
            "Let's keep the previous rate.",
            "单价十八点五。",
            "报价八十八。",
            "这次继续按上次的价格执行。",
            "还是沿用之前报价。",
            "价格保持不变。",
        ):
            with self.subTest(body=body):
                decision = OwnerReplyPolicy().evaluate(body)
                self.assertEqual(
                    decision.route,
                    OwnerReplyRoute.FORMAL_QUOTE_REQUIRED,
                )
                self.assertTrue(decision.commitments)

    def test_unclassified_numeric_commitments_fail_closed_to_formal_quote(self) -> None:
        for body in (
            "这个方案按 88。",
            "Final offer: 88.",
            "88 works for us.",
        ):
            with self.subTest(body=body):
                decision = OwnerReplyPolicy().evaluate(body)
                self.assertEqual(
                    decision.route,
                    OwnerReplyRoute.FORMAL_QUOTE_REQUIRED,
                )
                self.assertIn(OwnerReplyCommitment.PRICE, decision.commitments)

    def test_currencyless_price_detection_does_not_treat_quantity_as_price(self) -> None:
        for body in (
            "数量改为88件。",
            "这批可以做88件。",
            "每天做88件。",
            "可以报价88件。",
            "We can make 88 pieces per day.",
            "已收到第2版图纸，共3页、16处结构。",
            "Quantity 88 pieces; delivery in 15 days.",
            "Quantity twenty pieces; delivery in fifteen days.",
            "材料304不锈钢，材料用40Cr。",
            "公差按图纸±0.01，硬度HRC58-62。",
            "图号DWG-2026-001，用VMC850-01加工。",
            "一般公差ISO 2768-m，主轴转速8000 rpm。",
            "这是5轴加工件，颜色RAL 9005。",
            "孔径Ø20H7，轴径Ø20g6。",
            "平面度0.02，同轴度0.01，倒角C0.5，沉头90°。",
            "镀镍厚度8-12 μm，建议改用Q235B/304不锈钢。",
            "下午3点发货，图纸版本V2.1。",
            "这是5-axis machining，材料17-4PH。",
            "质量体系按ISO 9001:2015执行。",
            "热处理180℃保温2小时，孔配合H7，轴配合h6。",
            "管螺纹G1/4，NPT1/4。",
            "扭矩20 N·m，压力0.6 MPa。",
            "孔距100±0.02，板厚t=2.0，锥度1:10。",
            "喷砂80目，盐雾72h。",
            "还有三个技术问题，请确认第二版图纸。",
            "首批三十件，预计十五天交付。",
            "先安排十八件样品。",
            "预计每天加工88件。",
            "我们会按数量和交期计算报价。",
        ):
            with self.subTest(body=body):
                decision = OwnerReplyPolicy().evaluate(body)
                self.assertEqual(decision.route, OwnerReplyRoute.ORDINARY_REPLY)
                self.assertEqual(decision.commitments, ())

    def test_payment_terms_require_the_formal_quote_route(self) -> None:
        payment_replies = (
            "付款方式为 30% 预付款，余款发货前付清。",
            "30%预付，70%发货前付清。",
            "本单支持月结30天。",
            "付款方式：支付宝。",
            "Payment terms: Net 30.",
            "请对公转账，款到后安排生产。",
        )

        for body in payment_replies:
            with self.subTest(body=body):
                decision = OwnerReplyPolicy().evaluate(body)
                self.assertEqual(
                    decision.route,
                    OwnerReplyRoute.FORMAL_QUOTE_REQUIRED,
                )
                self.assertEqual(
                    decision.commitments,
                    (OwnerReplyCommitment.PAYMENT_TERMS,),
                )

    def test_quote_validity_requires_the_formal_quote_route(self) -> None:
        validity_replies = (
            "本报价有效期为15天。",
            "以上价格有效至2026年8月31日。",
            "Quote valid for 30 days.",
        )

        for body in validity_replies:
            with self.subTest(body=body):
                decision = OwnerReplyPolicy().evaluate(body)
                self.assertEqual(
                    decision.route,
                    OwnerReplyRoute.FORMAL_QUOTE_REQUIRED,
                )
                self.assertEqual(
                    decision.commitments,
                    (OwnerReplyCommitment.QUOTE_VALIDITY,),
                )

    def test_multiple_commitments_are_reported_once_in_stable_policy_order(self) -> None:
        decision = OwnerReplyPolicy().evaluate(
            "单价18.5元/件，人民币结算，付款方式为全款预付，本价格保留十天。"
        )

        self.assertEqual(
            decision.commitments,
            (
                OwnerReplyCommitment.PRICE,
                OwnerReplyCommitment.CURRENCY,
                OwnerReplyCommitment.PAYMENT_TERMS,
                OwnerReplyCommitment.QUOTE_VALIDITY,
            ),
        )


if __name__ == "__main__":
    unittest.main()
