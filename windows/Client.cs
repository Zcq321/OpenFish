using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Net.Http;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Markup;
using System.Windows.Threading;

partial class Client {
    const string url = "http://127.0.0.1:8787";
    readonly Window w;
    readonly Process server = new Process();
    readonly HttpClient http = new HttpClient(new HttpClientHandler { UseProxy=false, AllowAutoRedirect=false });
    readonly JavaScriptSerializer json = new JavaScriptSerializer();
    readonly DispatcherTimer poll = new DispatcherTimer {Interval=TimeSpan.FromMilliseconds(400)};
    ComboBox target, action, model;
    Button start, stop, web;
    TextBlock status, connection;
    string taskId, ticket, modelName;
    bool closing, polling;
    class Session {
        public string id, key, state, result, handoff;
        public int seconds, done, steps;
    }
    class Info {
        public string mode;
        public bool elevated;
        public Dictionary<string,string> models, permits;
        public Session session;
    }

    [STAThread] static void Main() {
        Directory.SetCurrentDirectory(AppDomain.CurrentDomain.BaseDirectory);
        bool first;
        using (var mutex = new Mutex(true, @"Local\OpenFish.Client.8787", out first)) {
            if (!first) { MessageBox.Show("客户端正在运行，请从任务栏打开。","OpenFish"); return; }
            try { new Client().w.ShowDialog(); }
            catch(Exception e) { MessageBox.Show("客户端无法启动："+e.Message,"OpenFish"); }
        }
    }
    T Get<T>(string name) where T:FrameworkElement {return (T)w.FindName(name);}
    Client() {
        using(var f=File.OpenRead(@"windows\Client.xaml")) w=(Window)XamlReader.Load(f);
        w.MaxHeight=SystemParameters.WorkArea.Height;
        target=Get<ComboBox>("Target"); action=Get<ComboBox>("Action"); model=Get<ComboBox>("Model");
        start=Get<Button>("Start"); stop=Get<Button>("Stop"); web=Get<Button>("Web");
        status=Get<TextBlock>("Status"); connection=Get<TextBlock>("Connection");
        web.Click+=(s,e)=> Process.Start(url);
        start.Click+=async(s,e)=>await Begin();
        stop.Click+=async(s,e)=>await Cancel();
        target.SelectionChanged+=(s,e)=>Refresh();
        action.SelectionChanged+=(s,e)=>Refresh();
        model.SelectionChanged+=(s,e)=>Refresh();
        poll.Tick+=async(s,e)=>await Watch();
        InitChat();
        w.Loaded+=async(s,e)=>await Boot();
        w.Closing+=(s,e)=>{
            if (closing) return;
            closing=true; poll.Stop();
            try { if(!server.HasExited) {server.StandardInput.WriteLine();server.StandardInput.Flush();} }
            catch (Exception) {}
            http.Dispose();
        };
    }
    async Task Boot() {
        try {
            server.StartInfo=new ProcessStartInfo(Path.GetFullPath(@"runtime\python.exe"),
                "-I -B -u -X utf8 -m openfish.windows --desktop --no-browser --client") {
                UseShellExecute=false,CreateNoWindow=true, RedirectStandardInput=true,
                RedirectStandardOutput=true, StandardOutputEncoding=Encoding.UTF8
            };
            server.Start();
            string token=Guid.NewGuid().ToString("N")+Guid.NewGuid().ToString("N");
            server.StandardInput.WriteLine(token);
            server.StandardInput.Flush();
            http.DefaultRequestHeaders.Add("X-OpenFish-Client",token);
            server.EnableRaisingEvents=true;
            server.Exited+=(s,e)=>w.Dispatcher.BeginInvoke(new Action(()=>{
                if (!closing) {poll.Stop(); connection.Text="服务已关闭";start.IsEnabled=web.IsEnabled=false;
                    status.Text="请先关闭已运行的 OpenFish 服务，再重新打开客户端。";}
            }));
            string line;
            do {
                line=await server.StandardOutput.ReadLineAsync();
                if (line==null) throw new IOException();
            } while(!line.Contains(url));
            if(closing)return;
            Drain();
            http.Timeout=TimeSpan.FromSeconds(120);
            http.DefaultRequestHeaders.Add("Origin",url);
            http.DefaultRequestHeaders.Add("Authorization","Bearer "+File.ReadAllText(@"state\chat.key").Trim());
            var d=await Read();
            if (d.mode!="windows")throw new IOException();
            connection.Text="●  本机在线";
            Get<Border>("Admin").Visibility=d.elevated?Visibility.Visible:Visibility.Collapsed;
            web.IsEnabled=true;
            LoadModels(d);
            Refresh();
            await Index(true);
            ready=true;
            LockChat(false);input.Focus();
        } catch(Exception) {
            notice.Text="无法启动，请关闭旧版 OpenFish 服务后重试。";
            connection.Text="未连接";
            status.Text="无法启动本机服务。请检查 8787 端口是否已被占用，或关闭旧版启动窗口后重试。";
        }
    }
    async void Drain() {
        try {await server.StandardOutput.ReadToEndAsync();} catch(Exception){}
    }
    async Task<Info> Read() {
        if(server.HasExited)throw new IOException();
        return json.Deserialize<Info>(await http.GetStringAsync(url+"/api/desktop"));
    }
    async Task<Session> Post(string path, object data) {
        if(server.HasExited)throw new IOException();
        using(var body=new StringContent(json.Serialize(data),Encoding.UTF8,"application/json"))
        using(var res=await http.PostAsync(url+"/api/desktop"+path,body)) {
            if((int)res.StatusCode==422) throw new InvalidDataException("请使用单行、非敏感的短草稿，最多 60 字。");
            if((int)res.StatusCode==409) throw new InvalidDataException("已有协作或模型已变更，请重新核对。");
            if((int)res.StatusCode==503) throw new InvalidDataException("无法启动桌面工具，请检查系统热键。");
            res.EnsureSuccessStatusCode();
            return json.Deserialize<Session>(await res.Content.ReadAsStringAsync());
        }
    }
    void LoadModels(Info d) {
        model.ItemsSource=d.models.Select(p=>new KeyValuePair<string,string>(p.Value.Split('·')[0].Trim(),p.Key)).ToList();
        permits=d.permits; labels=d.models;
        model.SelectedIndex=d.models.Count>0 ? 0 : -1;
        SyncVision(choices.SelectedItem as Choice);
    }
    Dictionary<string,string> permits, labels;
    void Refresh() {
        bool outside=target.SelectedIndex==1;
        if(!outside && action.SelectedIndex>=3)action.SelectedIndex=0;
        for(int i=3;i<5;i++) ((ComboBoxItem)action.Items[i]).IsEnabled=outside;
        Get<StackPanel>("Entry").Visibility=toolMode && action.SelectedIndex==0?Visibility.Visible:Visibility.Collapsed;
        if(model.SelectedIndex<0) {
            start.IsEnabled=false;
            status.Text="请先在工作台配置支持工具调用的视觉模型，再重新打开客户端。";
            return;
        }
        modelName=((KeyValuePair<string,string>)model.SelectedItem).Value;
        ticket=permits[modelName];
        Get<TextBlock>("Destination").Text=target.SelectedIndex==0 && action.SelectedIndex==0?"新建临时便签并在本机写入，不发送截图。":modelName=="mock"?"本机模拟，不发送截图。":
            "发送选区截图（最多 "+(action.SelectedIndex==0?2:1)+" 张）至 "+labels[modelName].Split('·').Last().Trim();
        status.Text=target.SelectedIndex!=0 ? "开始后点入目标并指向控件，按 Ctrl+Alt+F6 选定。只填写，不提交。":
            "开始后自动执行。临时便签关闭后即丢弃。";
        start.IsEnabled=true;
    }
    void Active(bool yes) {
        Get<StackPanel>("Form").IsEnabled=!yes;
        web.IsEnabled=!yes;LockChat(yes);
        start.Visibility=yes?Visibility.Collapsed:Visibility.Visible;
        stop.Visibility=yes?Visibility.Visible:Visibility.Collapsed;
        stop.IsEnabled=true;
    }
    async Task Begin() {
        bool fill=action.SelectedIndex==0;
        string text=fill?Get<TextBox>("Draft").Text:"";
        if(fill && String.IsNullOrWhiteSpace(text)){status.Text="请填写草稿内容。";return;}
        string a=new[]{"fill","observe","click","scroll_up","scroll_down"}[action.SelectedIndex];
        string t=new[]{"pad","window","notepad"}[target.SelectedIndex];
        Get<StackPanel>("Form").IsEnabled=false;start.IsEnabled=false;LockChat(true);
        try {
            var d=await Read();
            if(!d.permits.ContainsKey(modelName)||d.permits[modelName]!=ticket) {
                LoadModels(d);status.Text="模型配置或授权已刷新，请核对接收地址后重新准备。";return;
            }
            AllowSetForegroundWindow(server.Id);
            var s=await Post("",new {target=t,action=a,model=modelName,permit=ticket,automatic=true,
                external_fill=t=="window" && fill,remote_consent=modelName!="mock",text=text});
            taskId=s.id; Active(true); status.Text="正在执行，可随时停止。";
            poll.Start();
        } catch(InvalidDataException e) { status.Text=e.Message; }
        catch(Exception) { status.Text="无法开始，请检查本机服务和目标。"; }
        finally {if(taskId==null) {LockChat(false);Get<StackPanel>("Form").IsEnabled=true;start.IsEnabled=model.SelectedIndex>=0;}}
    }
    async Task Cancel(){
        stop.IsEnabled=false;
        try {
            var s=(await Read()).session;
            if(s!=null && s.id==taskId) await Post("/command",new{id=s.id,key=s.key,@event="stop"});
        } catch(Exception) {status.Text="请按 Ctrl+Alt+F11 停止。";}
        finally {stop.IsEnabled=true;}
    }
    async Task Watch() {
        if(polling || closing)return;
        polling=true;
        try {
            var d=await Read();var s=d.session;
            string msg="";
            if(s==null || s.id!=taskId) msg="会话已结束。请检查草稿。";
            else if(s.state=="completed") msg="已完成 "+s.done+" / "+s.steps+" 步。"+(String.IsNullOrWhiteSpace(s.result)?"请核对目标窗口。":"观察结果："+s.result);
            else if(s.state=="cancelled") msg="已停止，可修改任务后重试。";
            else if(s.state=="budget") msg="用量达到本机限额，请在工作台检查预算。";
            else if(s.state=="stopped" || s.state=="declined") {
                switch(s.handoff){
                  case "control":msg="无法确认目标控件。请点入标准空白编辑框后再选取。";break;
                  case "permissions":msg="请使用普通权限的目标应用，或先试临时便签。";break;
                  case "timeout":msg="本次已超时。重新准备即可再试。";break;
                  case "model_stop":msg="模型选择停止，没有执行这一步。请检查目标。";break;
                  case "model":msg="模型没有返回可用结果，请检查模型配置和用量。";break;
                  default:msg="协作已停止。请检查焦点、遮挡和编辑框是否为空。";break;
                }
            } else {
                string hint=s.handoff=="refocus"?"请点回便签并移开遮挡":s.state=="select" && target.SelectedIndex!=0?"指向目标控件，按 Ctrl+Alt+F6 选定":s.state=="selecting"?"正在检查控件":s.state=="ready"?"正在核对目标":s.state=="thinking"?"模型正在查看选区":"正在操作，请保持目标可见";
                status.Text=hint+"   ·   "+s.done+" / "+s.steps+" 步   ·   "+s.seconds+" 秒";return;
            }
            poll.Stop();taskId=null;Active(false);
            if(d.permits.ContainsKey(modelName) && d.models[modelName]==labels[modelName]) {
                permits=d.permits;ticket=permits[modelName];start.IsEnabled=true;
            } else LoadModels(d);
            status.Text=msg;
            if(s!=null && s.state=="completed") {
                SetTool(false);Line("tool",msg,null);
            }
        } catch(Exception) {status.Text="本机连接中断，按 Ctrl+Alt+F11 可停止操作。";}
        finally {polling=false;}
    }
}
