package com.lms.order_service.config;

import org.junit.jupiter.api.Test;

import java.io.IOException;
import java.io.InputStream;
import java.util.Properties;

import static org.assertj.core.api.Assertions.assertThat;

// The mock gateway lets anyone mark an order paid: an environment that sets nothing must not get it.
class PaymentDefaultsTest {

    private static Properties shipped() throws IOException {
        Properties props = new Properties();
        try (InputStream in = PaymentDefaultsTest.class.getResourceAsStream("/application.properties")) {
            props.load(in);
        }
        return props;
    }

    @Test
    void mockPaymentsAreOffUnlessAnEnvironmentTurnsThemOn() throws IOException {
        assertThat(shipped().getProperty("lms.payment.mock.enabled")).isEqualTo("${MOCK_PAYMENTS_ENABLED:false}");
    }

    @Test
    void theMockWebhookSecretHasNoPublicDefault() throws IOException {
        assertThat(shipped().getProperty("lms.payment.mock.webhook-secret")).isEqualTo("${MOCK_WEBHOOK_SECRET:}");
    }
}
