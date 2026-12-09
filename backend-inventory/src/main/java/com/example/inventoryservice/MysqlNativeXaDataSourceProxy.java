package com.example.inventoryservice;

import com.mysql.cj.jdbc.JdbcConnection;
import com.mysql.cj.jdbc.MysqlXAConnection;
import org.apache.seata.core.context.RootContext;
import org.apache.seata.rm.datasource.xa.ConnectionProxyXA;
import org.apache.seata.rm.datasource.xa.DataSourceProxyXA;
import javax.sql.DataSource;
import java.sql.Connection;
import java.sql.SQLException;

/** Same native Connector/J XA adapter as the trade owner, including recovery. */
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
    @Override protected Connection getConnectionProxyXA() throws SQLException{
        return nativeConnection(phaseTwoPool.getConnection());
    }
}
