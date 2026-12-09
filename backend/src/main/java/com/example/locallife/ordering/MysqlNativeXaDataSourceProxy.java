package com.example.locallife.ordering;

import com.mysql.cj.jdbc.JdbcConnection;
import com.mysql.cj.jdbc.MysqlXAConnection;
import org.apache.seata.core.context.RootContext;
import org.apache.seata.rm.datasource.xa.ConnectionProxyXA;
import org.apache.seata.rm.datasource.xa.DataSourceProxyXA;
import javax.sql.DataSource;
import java.sql.Connection;
import java.sql.SQLException;

/** Connector/J 9 native XA; avoids Druid's 5/6/8-only driver-version dispatch. */
public class MysqlNativeXaDataSourceProxy extends DataSourceProxyXA {
    private final DataSource phaseTwoPool;

    public MysqlNativeXaDataSourceProxy(DataSource pool, DataSource phaseTwoPool) {
        super(pool);
        this.phaseTwoPool = phaseTwoPool;
    }
    private ConnectionProxyXA nativeConnection(Connection pooled) throws SQLException{
        try{
            var physical=pooled.unwrap(JdbcConnection.class);
            var nativeXa=new MysqlXAConnection(physical,false);
            var proxy=new ConnectionProxyXA(pooled,nativeXa,this,RootContext.getXID());
            proxy.init();return proxy;
        }catch(SQLException|RuntimeException failure){pooled.close();throw failure;}
    }
    @Override protected Connection getConnectionProxy(Connection connection) throws SQLException{
        return RootContext.inGlobalTransaction()?nativeConnection(connection):connection;
    }
    // Recovery/phase two also needs the native factory, including a new RM process.
    @Override protected Connection getConnectionProxyXA() throws SQLException{
        return nativeConnection(phaseTwoPool.getConnection());
    }
}
