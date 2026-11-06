# gif-on-screen

배경이 투명한 GIF를 Windows 바탕화면 위에 띄워 주는 작은 프로그램입니다.

## 기능

- 테두리 없는 투명 창에 GIF 애니메이션을 띄웁니다.
- 왼쪽 버튼으로 끌어서 위치를 옮길 수 있습니다.
- 우클릭 메뉴에서 다음을 설정할 수 있습니다.
  - **GIF 바꾸기 / 기본 GIF로 되돌리기**
  - **항상 위에 표시**
  - **위치 고정**: 켜면 드래그해도 움직이지 않습니다.
  - **크기**: 50%부터 200%까지
  - **종료**
- 위치, 크기, 고른 GIF는 `settings.json`에 저장되어 다음 실행 때 복원됩니다.

## 필요한 것

- Windows
- Python 3 (tkinter 포함)
- Pillow

```bash
pip install pillow
```

## GIF 준비

저장소에는 이미지가 들어 있지 않습니다. 띄울 GIF는 직접 준비해 주세요.

- 처음 실행하면 파일 선택 창이 뜹니다. 고른 GIF는 기억되어 다음 실행 때 다시 뜹니다.
- 나중에 우클릭 메뉴의 **GIF 바꾸기**로 언제든 바꿀 수 있습니다.

## 실행

`run.bat`을 더블클릭하거나 다음을 실행합니다.

```bash
pythonw gif_on_screen.pyw
```

다른 GIF를 바로 띄우려면 경로를 넘깁니다.

```bash
pythonw gif_on_screen.pyw "C:\path\to\other.gif"
```

## Windows 시작 시 자동 실행

시작 폴더(`shell:startup`)에 `pythonw.exe "<이 폴더>\gif_on_screen.pyw"`를 실행하는 바로가기를 만듭니다.

## 참고

- 투명 처리는 GIF의 투명 픽셀을 그대로 사용합니다. 배경이 흰색인 GIF는 흰 배경까지 보입니다.
- 창은 작업 표시줄에 나타나지 않습니다. 종료는 우클릭 메뉴에서 합니다.
