package com.example.inventoryservice;

import org.apache.seata.core.context.RootContext;
import org.junit.jupiter.api.*;
import org.springframework.mock.web.*;
import org.springframework.test.util.ReflectionTestUtils;
import jakarta.servlet.ServletException;
import static org.assertj.core.api.Assertions.*;

class InventoryXaIdentityTest {
    final String read="read-credential-abcdefghijklmnopqrstuvwxyz",write="write-credential-abcdefghijklmnopqrstuvwxyz";
    InternalIdentityFilter filter;
    @BeforeEach void setup(){filter=new InternalIdentityFilter(read,write);ReflectionTestUtils.setField(filter,"xaEnabled",true);}
    @AfterEach void clear(){RootContext.unbind();RootContext.unbindBranchType();}
    MockHttpServletRequest request(String path,String token,String xid){
        var r=new MockHttpServletRequest("POST",path);r.setServletPath(path);r.addHeader("X-Inventory-Service-Token",token);
        if(xid!=null)r.addHeader("X-Ordinary-Order-Xid",xid);return r;
    }
    @Test void trustedXidBindsOnlyForRequestAndIsClearedWhenHandlerFails() throws Exception{
        var r=request("/internal/inventory/xa-reservations",write,"172.18.0.240:8091:1234");var response=new MockHttpServletResponse();
        assertThatThrownBy(()->filter.doFilter(r,response,(req,res)->{
            assertThat(RootContext.getXID()).isEqualTo("172.18.0.240:8091:1234");throw new ServletException("handler failed");
        })).isInstanceOf(ServletException.class);
        assertThat(RootContext.getXID()).isNull();
    }
    @Test void readCredentialCannotBindXa() throws Exception{
        var response=new MockHttpServletResponse();filter.doFilter(request("/internal/inventory/xa-reservations",read,"172.18.0.240:8091:1234"),response,(r,s)->fail("unauthorized"));
        assertThat(response.getStatus()).isEqualTo(403);assertThat(RootContext.getXID()).isNull();
    }
    @Test void missingXidOrLegacyEndpointCannotAdoptXa() throws Exception{
        var response=new MockHttpServletResponse();filter.doFilter(request("/internal/inventory/xa-reservations",write,null),response,(r,s)->fail("missing context"));assertThat(response.getStatus()).isEqualTo(409);
        response=new MockHttpServletResponse();filter.doFilter(request("/internal/inventory/commands",write,"172.18.0.240:8091:1234"),response,(r,s)->fail("legacy"));assertThat(response.getStatus()).isEqualTo(400);
        assertThat(RootContext.getXID()).isNull();
    }
    @Test void unexpectedPriorContextIsRejectedAndCleaned() throws Exception{
        RootContext.bind("untrusted-old-thread-context");
        assertThatThrownBy(()->filter.doFilter(request("/internal/inventory/xa-reservations",write,"172.18.0.240:8091:1234"),new MockHttpServletResponse(),(r,s)->fail("dirty"))).isInstanceOf(IllegalStateException.class);
        assertThat(RootContext.getXID()).isNull();
    }
}
