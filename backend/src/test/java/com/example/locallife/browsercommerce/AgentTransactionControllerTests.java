package com.example.locallife.browsercommerce;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.springframework.mock.web.MockHttpServletRequest;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import java.util.List;
import static org.assertj.core.api.Assertions.*;
import static org.mockito.Mockito.*;

class AgentTransactionControllerTests {
    ObjectMapper json=new ObjectMapper();
    @Test void absentPreviewReturnsEmptyObjectAndNoConfirmation() throws Exception {
        var commands=mock(TransactionCommandService.class);when(commands.current(any())).thenReturn(json.nullNode());
        var controller=new AgentTransactionController(commands);var request=new MockHttpServletRequest();request.addHeader("Authorization","Bearer server-token");
        var body=json.readTree("{\"context\":{\"sessionId\":\"s\",\"taskId\":\"t\",\"taskRevision\":0,\"candidateScopeId\":\"c\"}}");
        var out=controller.operate("current",body,request,new UsernamePasswordAuthenticationToken("user-1","unused",List.of()));
        assertThat(out.data().isObject()).isTrue();assertThat(out.data().isEmpty()).isTrue();verify(commands).current(any());verifyNoMoreInteractions(commands);
    }
    @Test void invalidTaskBindingNeverReachesCommandService() throws Exception {
        var commands=mock(TransactionCommandService.class);var controller=new AgentTransactionController(commands);var request=new MockHttpServletRequest();request.addHeader("Authorization","Bearer t");
        var body=json.readTree("{\"context\":{\"sessionId\":\"s\",\"taskId\":\"\",\"taskRevision\":-1,\"candidateScopeId\":\"c\"}}");
        assertThatThrownBy(()->controller.operate("confirm",body,request,new UsernamePasswordAuthenticationToken("u","unused",List.of()))).isInstanceOf(TransactionBackendClient.Failure.class);verifyNoInteractions(commands);
    }
}
